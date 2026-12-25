# Changelog

All notable changes to SPLICE87 (formerly Film Editor), by Lamadrid Labs. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/):

- **PATCH**: fixes, documentation, branding and non-breaking maintenance.
- **MINOR**: new backward-compatible capabilities and integrations.
- **MAJOR**: breaking changes, with migration instructions.

## 1.40.0 — 2026-12-25

Release notes: [docs/releases/1.40.0.md](docs/releases/1.40.0.md).

### Added (Voice Lab continuity, experimental)

- **Narration that sounds like one performance** (`scripts/voice_continuity.py`, [guidance](references/voice-lab.md#one-performance-continuity)):
  four ways of generating the same passage in one model load, measured at the same joins, and a blind listening page with a
  separate key. The engine worker can continue from earlier sentences (`context`) while the identity stays with the genuine
  reference. No strategy is adopted until the voice's owner has listened.
- **Preflight** for a narration run: environment, model files, drive speed, room, host admission and, with `--probe`, the
  speech tokenizer alone with its real error.

### Fixed (Voice Lab)

- A model load goes through the host resource broker, with Qwen 1.7B's measured 17 GB peak instead of a smaller declared
  figure, and checks the drive first. No absolute swap limit is involved. Under 48 GB, close Adobe apps first; hosts
  under 24 GB cannot load Qwen 1.7B.
- Weight files are read completely before the GPU uses them. Weights read on demand from a busy USB drive ended in a GPU
  timeout, one cause of "speech tokenizer not loaded".
- "Speech tokenizer not loaded" now carries the engine's own reason, and stops the job before any take is attempted.

## 1.39.1 — 2026-12-25

Release notes: [docs/releases/1.39.1.md](docs/releases/1.39.1.md).

### Fixed

- **Channel films are copy-only.** In 1.39.0 `vault.py reclaim-plan`/`reclaim-apply` accepted a film inside a channel
  folder and could remove media a sibling film still uses; a record copied deeper inside a production could also answer
  for it. Only `vault.py archive` and `cleanup.py archive-products --vault` now read a channel film's own record, and only
  for a direct child of the channel with its own project file or CLAUDE.md and a real (not linked) record.
  A film with its project only in a sub-folder, or `Channel/Season/Film`, is no longer accepted. This holds for a channel
  directly under a configured production root; elsewhere each recorded film folder is its own production, as before.

## 1.39.0 — 2026-12-24

Release notes: [docs/releases/1.39.0.md](docs/releases/1.39.0.md).

### Added (Film School and Motion Lab, experimental)

- [Illustrator vector studies](references/creative-lab/film-school/motion-lab.md#illustrator-plates) reuse app discovery, scheduling, recovery and signed evidence. A fictional two-board drawing exercises editable paths, type, global swatches and shared symbols. Native validation and founder review remain pending.
- [Thirteen opt-in lessons](references/creative-lab/film-school/field-guide.md), timecoded studies, narrative briefs and paper-edit review alongside the existing Creative Lab.
- Six [native exercise specifications](references/creative-lab/film-school/motion-lab.md) including new editable After Effects diagram, locator and title generators. Native proof and founder review remain pending.
- Six [illustrated genre studies](references/creative-lab/film-school/storyboards.md#six-films-on-paper) with title, palette, composition and sound decisions. An [identity rehearsal](references/creative-lab/film-school/field-guide.md#choose-an-identity) tests the need for a treatment before native work.
- Two [paper storyboards](references/creative-lab/film-school/storyboards.md), narration and listening exercises, optional checks on the order of evidence and locally readable HTML from the same sources.

### Added (essay writing)

- [The essay-writing method](references/essay-writing.md) for an audiovisual essay: argument cards, a separate job for each reader,
  evidence in the right medium, a voice test and one scored script for the director's approval before production.

### Added (music-led studies and maintenance, first proposed as 1.35.0 in #143)

- **Music-led multicamera studies** (`scripts/music_composition.py sync|render`, `references/music-composition.md`): measured
  audio alignment between recordings, beat-indexed cuts, panel collages, musical colour changes and waveforms inside title mattes,
  rendered to a new file outside Premiere.
- `scripts/studio_reclaim.py` previews, and with `--apply` removes, bounded sets of expired renderer binaries and orphaned
  disposable scratch jobs that SPLICE87 itself created. Quarantine of anything else stays with `housekeeping.py`.
- `tools/worktrees.py complete --adopt` registers a clean, idle worktree made by hand, so it can be retired by the usual gates.

### Fixed

Fixes from the NS001 closeout (a 25 fps essay film; evidence in the production's retrospective).

- **A film kept inside a channel folder answers with its own lifecycle record** (`Channel/Film`) at the lifecycle gate.
  The channel folder must not be a production itself (no record, `.film-editor/`, `CLAUDE.md` or project file at its top);
  otherwise it still answers for everything inside. `cleanup.py archive-products --vault` accepts such a film; the commands that
  remove files still refuse it.
- **The review gate can pass a film that is not 30 fps or has intended blacks.** `review_gate.py check` takes `--fps` and
  `--black-ok START-END`, hands them to `verify_export.py` and records them. The defaults are unchanged, an undeclared
  black inside the film still fails (one at its head or tail is a note), and every black inside a declared range needs an `attest --look` on that exact export. `native_finish.py`
  passes them on (`--gate-fps`, `--gate-black-ok`); distribution reuses them only from a passing final gate on the same bytes.
- **Compaction no longer releases Premiere when nobody waits.** A build between two saves lost its lease. A later waiter gets
  it by the ordinary idle rule.
- **`session.py startup` no longer hashes every production's large files** before it says READY (over 10 minutes on a full
  drive). `storage.py preflight` and `storage.py duplicates` still report duplicates.
- **A Voice Lab batch that cannot work stops at once.** Before loading, `voice_lab.py` names a speech tokenizer that
  is missing, empty or mixed with macOS `._*` files, and `doctor` and `setup` see it too. The worker stops when a model part
  is not loaded, or when nothing has worked and different texts and references fail with the same words (or different texts, with a single reference).

## 1.38.0 — 2026-12-24

Release notes: [docs/releases/1.38.0.md](docs/releases/1.38.0.md).

### Added

- **Picture QA** (`scripts/picture_qa.py`): missing panels beside a picture, text over faces, text held for less than its
  reading time, small text, cut faces and returning pictures, found on the finished file or on an offline preview with
  ffmpeg and on-device Vision. Every report names what it did not judge. `--against` shows which seconds a correction
  changed. `review_gate.py check` runs it, and each serious finding must be looked at.
- **One final approval** (`delivery.py approve`): the director's words bound to the SHA-256 of the exact exports close the
  creative findings as `accepted_exceptions`, never as passes. Technical, runtime and integrity checks still block, failed
  facts stay open findings, and a fault found after the approval opens it again.
- **Requirements per film** (`intent.py add --film`, `intent.py redirect`): a film's change of direction retires its older
  instructions without touching other films in the same project. `intent.py carried` names the sources a rebuild leaves out.
- `review_gate.py lessons stats` counts full exports and export minutes per production.
- **Studio housekeeping** (`scripts/housekeeping.py`, `splice.py housekeeping`, `references/housekeeping.md`): a read-only
  audit across productions (free space, generically named Adobe projects, recent-file lists, quarantined
  items, and a repository's worktrees with `--checkout`); pruning of dead or generic entries from the After Effects and Premiere recent-project lists, only
  while the application is closed and with a backup; and a same-volume quarantine with a manifest and `restore`. It is a
  checkpoint after closeout and at the end of an engineering session. Tested on synthetic preferences; pruning has not yet
  been confirmed in a relaunched application.

### Changed

- **One full export per finish.** `native_finish.py` applies a loudness correction to the file just exported, with the picture
  copied bit for bit, and no longer exports the film again for 0.1 dB. A clipped mix still goes back to Premiere.
- `native_finish.py` runs the review gate on what it delivers, and packages from the current `delivery.py template` need it
  passed. Packages written before this version get a note instead.
- New proofs must also cover `story`: one human scene and the last image. Approvals already recorded keep their coverage.
- Lessons on rebuilds, sound repairs and endings are more precise in the seed register.

### Fixed

- Verifying an archive checks the vault's identity once before and once after the pass, not once per file, and
  the steps of one closeout share their digests. Verifying a real archive of 18,291 files went from about 20 minutes to 5
  seconds when nothing had changed; changed files are always read again.
- Digests are no longer reused on exFAT, FAT or network volumes: there a file changed under the same size and date looks
  unchanged. Those files are read in full every time.
- Links to installed skills inside a project, and links the archive recorded, no longer block a closeout.

## 1.37.0 — 2026-12-22

Release notes: [docs/releases/1.37.0.md](docs/releases/1.37.0.md).

### Added

- **Distribution Studio** (`scripts/distribution_studio.py`, `references/distribution-studio.md`, skill `compat/distribution-studio`,
  installed as `distribution-studio`): one engine that publishes finished work on YouTube and Instagram for many isolated
  brands. Guided, resumable onboarding; legal pages; approvals bound to exact files and text; restart-safe scheduled publishing
  without duplicates; per-brand and global emergency stops that also pull back videos already scheduled on YouTube;
  readings and growth reports; read-only inspection and reversible migration of an existing studio. New brands start with
  publishing off. Tested with simulated platforms, not yet on a live account (`docs/distribution-studio.md`).
- `install.sh` links the `distribution-studio` skill for Claude Code and Codex.

## 1.36.1 — 2026-12-20

Release notes: [docs/releases/1.36.1.md](docs/releases/1.36.1.md).

### Changed (CI and release, from the 2026-12-20 retrospective, incident A2)

- `validate` runs once per change: pull requests through their `pull_request` run, `main` through its push run
  (pushes to PR branches no longer start a second full run), and each unittest module runs once, in the whole-suite
  step (78 duplicate module runs removed). The six test files with their own runners and the optional-extras venv keep their steps. Coverage is unchanged.
- `release` workflow: when `validate` passes on a push to `main`, it publishes the version SKILL.md names, if it
  is not tagged yet, through `tools/release.py publish` and all of its gates. No agent watches CI.
- Identity guard: owner-authorised, author-only published exceptions for the already-public GitHub merges of
  PR #146 (aa26401) and PR #148 (13b4b5a). History is not rewritten; every other commit is still checked.

## 1.36.0 — 2026-12-20

Release notes: [docs/releases/1.36.0.md](docs/releases/1.36.0.md).

### Fixed

- Save and yield Premiere after a settled memory pause in a marked disposable native build with save authorization. The handoff backs up the fixture, verifies the saved project and closes only its own Premiere document before releasing the exact lease generation.
- **Native build: two different files with the same name no longer become one Premiere item.** Premiere names an imported item after its file name, and the builder keyed imports by that name. So a plan placing several After Effects packages (each renders `composition.mov`) silently used the first package's movie for all of them. `validate_plan` now refuses, for every plan and before Premiere is touched, two files whose names match (case and Unicode form ignored). Reusing an existing project item from a different file of the same size now also requires identical content (SHA-256), so a later version's graphic can no longer silently reuse an earlier one. Found in production; covered by `tests/test_native_build.py` `PremiereNameCollision`.

### Added (Adobe scheduling, from the 2026-12-20 Annecy incident)

- `scripts/adobe_scheduler.py`: priority queue and automatic handover for Premiere between sessions; per-phase time
  and token budgets (Codex tokens read from the thread rollout); QC and correction cycles bounded per deliverable and
  director round; cooperative preemption at saved checkpoints (`checkpoint` yields with exit 10); safe automatic
  release of an idle, compacting or offline holder when someone waits (nothing in flight, project saved after the
  last mutation, generation re-checked under the lease lock; no process signalled); `precompact` (PreCompact hook,
  `install-hook`) writes a persistent checkpoint before compaction. `session.py claim --premiere` honours grants and
  better-priority waiters; `premiere_client.py` records each mutation. `references/adobe-scheduling.md`.
  Enforced at the write boundary: `write_gate` in `premiere_client.py` and a Premiere MCP PreToolUse hook;
  `op_gate` before every new After Effects / Photoshop operation (no starvation); a Codex thread whose last turn
  ended over 2 h ago no longer owns its leases, though the shared app-server pid lives (`session.py`); tokens
  measured from the Codex rollout or the Claude Code transcript, with a measured whole-hold budget; PreCompact hooks
  for Claude Code and Codex (`install-hook [--codex]`, existing hooks kept).
  Tests: `tests/test_adobe_scheduler.py` (37).

### Added (review gate and lesson register, from the 2026-12-20 studio retrospective)

- `scripts/review_gate.py`: one gate between an export and the director. It runs `verify_export.py` and `audio_qa.py`,
  refuses a cut or final until an approved short proof covers hook, music and identity with the scope frozen (a
  waiver still names a proof), requires a timestamped listening note for every high audio flag and every hard lesson
  (bound to the export's SHA-256), and keeps a machine-readable lesson register whose recurrences and gate catches
  `lessons stats` reports. A production's taste stays scoped to it until a second film earns it a studio place.
  Seed: `assets/templates/lessons.example.json`. Tests: `tests/test_review_gate.py`.

### Changed (storage)

- `storage.py`: a policy that names `"host_policy"` (the workstation's storage-policy.json) takes its free-space floor
  from there, raising the refusing tier and never lowering it; an unreadable named host policy fails closed. The live
  policy refused disk-intensive jobs only below 8 GB while the workstation minimum was 100 GiB.

### Added (Voice Lab)

- Voice Lab performance scripts and prosody measurement: a JSON paragraph can be written sentence by sentence
  (`sentences`), each with its own `direction`, `pause_after_s` and `reference` (one library segment of the owner's
  own speech, never a rejected take); `*word*` marks the intended stress (plain in subtitles, capitals for the
  engine, `narrate --emphasis caps|none`). `prosody` measures sentence closure, pitch resets, stress on the marked
  word, phrase length and audible joins for a session or a recording, against the script (whisper.cpp word
  timings plus a numpy analysis in the engine environment). `review` builds a level-matched comparison page with
  instant A/B at the same sentence, the owner's recording as reference, ratings, a preferred take and notes saved
  locally (127.0.0.1) to `feedback.jsonl`. English and Spanish.
- Voice Lab (`scripts/voice_lab.py`, `references/voice-lab.md`, skill alias `compat/voice-lab`, installed as `voice-lab`):
  a permanent, local, consent-first narration voice library. `register` (explicit consent statement; someone else's
  voice needs a signed record), `ingest` (validation for length, sample rate, clipping, room noise and level; gentle
  cleanup only; local whisper.cpp transcription and utterance segmentation), `clone` (zero-shot performance
  profiles per register and language, recorded in the voice identity registry with engine, model revision, licence
  and consent pointer), `audition` (identical original sides for every engine and profile, level-matched, blind,
  with real recordings hidden as controls; speed and memory measured), `narrate` (scene and paragraph scripts in
  Markdown or JSON, sentence-group chunks against long-form drift, takes, pauses, directions, a pronunciation
  lexicon), `regenerate` (one paragraph, new takes or a chosen one), `export` (verified PCM 24-bit 48 kHz WAV per
  scene and master, raw and processed, SRT/VTT, timestamped transcript, metadata marked synthetic), `approve`
  (bound to the reference bytes, after listening), `archive` (copy-first, SHA-256 verified), `doctor`, `setup`,
  `list`, `lexicon`. `train` is refused until an engine has a verified fine-tuning route on the host.
- Engines run in their own pinned environment through a niced worker (`assets/voice-lab/worker_mlx.py`), one at a
  time, admitted on free memory and storage, and exit after each job: Qwen3-TTS 1.7B Base (primary) and 0.6B Base,
  Chatterbox Multilingual V3, all through MLX Audio 0.6.12 at immutable model revisions
  (`assets/voice-lab/engines.json`, `requirements-mlx.lock.txt`). Models share the Hugging Face cache, so nothing
  downloads twice.
- Recording kit with original English and Spanish scripts in three tiers (`references/voice-lab-recording-kit.md`).
- `voice_lab.py note` keeps listening verdicts and the speaker's linguistic identity (accent, origin, cadence) in
  the private voice record; audition pages show the identity so listeners judge against the person.
- `voice_lab.py mic-check` measures the room by band and the speaking level live before a session (capture deleted).
- `ingest` reads language and register from kit file names; `--force` only re-ingests, and a rejected recording
  is stored only with `--accept-rejected`, as a draft whose profiles cannot be approved.
- Storage guard after the 2026-12-18 incident (`docs/incidents/2026-12-18-voice-lab-runaway-test-wav.md`):
  - Temporary files go only to a scratch folder on the production drive, with no internal fallback.
  - Every subprocess has a time limit and a watchdog on the job's total growth and on the internal disk's
    permanent minimum.
  - Scratch is cleaned on success, failure and interruption, and swept after a kill.
  - Speech engines get a runaway ceiling.
  - exFAT '._' sidecars are removed.
  - The tests run under the same limits, with regression tests for each safeguard.

## 1.35.0 — 2026-12-16

Release notes: [docs/releases/1.35.0.md](docs/releases/1.35.0.md).

### Added

- Owner-authorised storage override. When the owner explicitly authorises a production to continue below the
  internal reserve, `storage.py authorise-override --project ROOT --by OWNER --basis "their words"` records it once:
  a hard `other` requirement in the production ledger (or `--ledger-id` for an existing one) and
  `<root>/.film-editor/storage-override.json`, cross-referenced. Every gate (`storage.py gate`, `gate_or_exit`,
  `watch`, `status`), storage preflight, `scratch.py`, `heavy_queue.py` admission, `native_build.py`,
  `native_finish.py`, `session.py` status and startup, orchestration worker briefs and `splice.py run`/`resume` apply
  it automatically to that production and report `OVERRIDE (authorised by ...)` instead of BLOCKED. `show-override`
  and `revoke-override` (history kept, ledger entry withdrawn) complete it; an optional expiry ends it. Productions
  without a record behave as before.
- A never-overridable OS floor (`os_floor_gb`, default 30 GiB internal): no override, the owner's record or the
  per-job `--storage-override` flag, runs below it or admits a job whose estimated need exceeds free space minus it.
- `heavy_queue.py` storage admission: a job that declares `project`, `need_gb` or `target` passes the storage gate and
  the OS floor when it starts (a refusal is recorded, never waited on) and runs with `$SPLICE87_PRODUCTION` set.

### Fixed

- A mounted external scratch or production drive that is slow to answer `diskutil info` (busy with a render) no
  longer refuses the job with "Reconnect the drive". The UUID check retries with backoff, then confirms the volume by
  the mount fingerprint recorded when its UUID was last read (job scratch alone may also continue on its mount, with
  the UUID reported unverified); a remounted drive without a fresh UUID, a same-name twin or a different UUID is still
  refused.

### Changed

- The per-job `--storage-override` flag no longer goes below the OS floor (30 GiB free on the internal volume).

### Added

- Host resource broker (`scripts/resource_broker.py`): host-wide CPU and memory reservations for heavy work across every session, harness, repository and production, with no daemon (a flock-guarded ledger). It provides admission against a host budget that protects running Adobe applications, live-signal backpressure (pressure, swap-out rate, free memory), priority for interactive Adobe work, refusal of duplicate jobs, bounded waits with backoff and a retry budget, worker grants that never lower quality, reclaim of dead or reused-pid holders with checkpoint recovery, and detection of heavy processes that run without a reservation. `scratch.py run`, `heavy_queue.py`, `transcribe.py`, `frame_sample.py`, Adobe operations and live native builds reserve through it. Exit codes 75, 76 and 77 mean deferred, duplicate and too large for the host. A standalone copy can be installed outside the skill (`resource_broker.py install`).
- Display sleep no longer stalls Adobe work: operations and live builds hold `caffeinate -d -i -u -w <pid>` (`scripts/power_assertion.py`), and the readiness probe waits (bounded) for the display.
- Project-backup rollback policy for the production lifecycle (two editorial masters, one project backup). With `"retention": {"rollback": "project-backup"}` in `.film-editor/versions.json`, the version authority keeps only the newest verified version of each film (`storage_plan.project_backup_rollback`; `keep_rollback` is ignored, and an older version whose master has gone is superseded rather than `unverified`), and `native_retention.py` defaults to and allows `--keep 1`: the superseded version sequence and the nests only it used leave at the first validated revision, and the verified pre-retention project copy that every apply writes is the rollback. Approved, delivered, pinned, active, nested-in-kept and unrecorded sequences are still kept. Without the setting nothing changes (latest plus one rollback, `--keep` at least 2).
- `retention.py validate-tree --project ROOT --master FILE`: validates the export for the sequence native_finish exported (read from `FILE.qa.json`, which must match the master's sha256 and record loudness and true peak within target) and for every versioned sequence it nests in the saved project, each under its own film key (created from the name when absent; names without a version are reported, never guessed).

### Changed

- The After Effects readiness script timeout went from 30 s to 90 s. After a timeout, a valid readiness marker counts as evidence that the probe completed. The operation then stops before any composition script, and the holder can release the lease.
- Adobe operation leases record the operation process and a heartbeat, and persist each osascript call as it is dispatched. A `running` lease whose operation process is provably gone can be released by its holder when every persisted call returned. Timeouts during build, run or render scripts keep the existing rule.
- `heavy_queue.py` waits are bounded (`--wait-max`, default 3600 s; exit 75, resumable).

## 1.34.0 — 2026-12-14

Release notes: [docs/releases/1.34.0.md](docs/releases/1.34.0.md).

- Budgeted job commands route conventional temporary files to their job directory. External scratch paths refuse missing mounts and paths that resolve outside the volume. Concurrent scratch reservations account for the configured space floor.
- Premiere export monitoring shows output activity during a blocking connector call. An ambiguous connector result preserves the export file and requires reconciliation before retrying.
- A persisted task permits two retries after its initial attempt. A completed attached engineering worktree can be queued for guarded retirement. Patch equivalence alone cannot preserve a unique merge commit.
- Creative proofs use timestamped audiovisual evidence, platform-specific compositions and checks against previously approved choices.

## 1.33.1 — 2026-12-12

Release notes: [docs/releases/1.33.1.md](docs/releases/1.33.1.md).

### Fixed

- Photo stills no longer stop a native build (#53, native acceptance step 11c, Premiere 26.5.3). Premiere conforms a
  still to its own 29.97 fps item timebase and reports its source timing from 3600 s, so in a 30 fps sequence a still
  arrived one frame short and its readback failed. Readback now judges a still on its timeline span only (a still has
  no source timing), allows it to end at most one sequence frame early (never late), and the builder extends a short
  still to its planned end with `trim_clip`, which keeps the clip ID, then reads it back exactly. It refuses when
  anything else occupies the missing frame. Clip checks are unchanged. The full read this needs is first compared with
  the builder's own model, so an unexpected clip still stops the build there rather than being adopted.
- `splice.py status` and the cut phase no longer count macOS AppleDouble `._` companions on exFAT as review exports
  (#53), using the same `storage.is_appledouble` check as retention.

## 1.33.0 — 2026-12-11

- Heavy jobs (renders, encodes, model inference, long verifications) go through `scripts/heavy_queue.py`: one
  machine-wide slot by default, a memory-pressure and swap gate, measured peak memory per job and resume after an
  interruption. Orchestration reference: collaboration is not unlimited simultaneous execution.
- `vault.sha256` streams in a fixed 4 MiB buffer and reads around the macOS buffer cache (F_NOCACHE).
- `lifecycle.py set --hash-journal FILE`: a resumable archive verification that reuses only digests of files unchanged
  since they were hashed (device, inode, size, mtime, ctime) within `--journal-max-age` hours, and records the reuse
  in the evidence.
- Approval keeps four facts separate: technical validation, factual verification, creative approval and archival
  authorization. `delivery.json` → `director_acceptance` records the director's creative approval and archival
  authorization in their own words; with both, fact-check and failed-review findings are carried as `open_findings`
  in the package and the Approved record instead of blocking, never converted into exceptions or passes.
  Technical validation and review-record integrity still block (`delivery.py`, `lifecycle.py`, tests).
- `references/lifecycle.md`: the four facts, and production closeout as the standard final stage.
- `references/premiere.md`: `move_clip` left invisible overlay extensions; re-place instead.
- `references/delivery-qa.md`: overlays checked on the export against faces, signs and vertical UI zones.
- `references/orchestration.md`: productions run concurrently; an operation is blocked only by a real technical, safety or resource dependency.
- One exclusive publish for every volume, including macOS exFAT (no hard links, no `renamex_np(RENAME_EXCL)`; both fail with errno 45): `scripts/exclusive_publish.py`, used by `storage_plan.publish_output` (`native_finish`, `plan_preview`), `vault` (JSON, archive copies, relink, reclaim moves), `takeout_import`, `archive_previews`, `photos_import` and the Adobe attestation key. A copy goes to a hidden `.splice87-partial-<pid>-*` beside the destination, is fsynced and checked by size and SHA-256, and is then published by hard link, exclusive rename or, on exFAT, a locked checked rename; the source is removed only afterwards and an existing destination is never replaced. An interruption leaves at most a hidden partial or stale lock, which the next publish into that folder sweeps, never a file under the final name. Residual risk on exFAT: a program outside SPLICE87 creating the same name in the instant between the check and the rename would be replaced. Supersedes #137.
- exFAT: `archive-products` keeps nested collections and reports verification correctly; AppleDouble files are not Premiere projects (with 1.32.0's `storage.is_appledouble`).
- `native_build.py` snaps plan source in-points (video `sourceIn`, audio `sourceIn`, package layer `src_in`) to the sequence frame grid, moving an explicit out-point by the same amount. An off-grid in-point from a variable-frame-rate phone copy landed one frame early in a native build and failed the readback. Canonical sources (`source_sha256`) keep their own grid.
- `motion_render.swift` draws photos upright: images and footage frames are decoded with `kCGImageSourceCreateThumbnailWithTransform` at full size, as `subject_mask.swift` does, so a phone JPEG stored sideways (EXIF orientation 6) no longer renders rotated in studies.
- Validated lessons from a finished production in the craft, structure, sound, discovery, motion and publication references.
- `lifecycle.py set local-cleanup --originals-archive REL` (repeatable; also `verify`): deliverable media kept outside
  the production pass only with a byte-identical (size and SHA-256) copy in a verified vault envelope, re-hashed
  against its manifest; the envelopes are recorded for the Archived step. Before, such media always refused.
- The vault guard and production discovery no longer read AppleDouble `._*.prproj` companions as Premiere projects
  (a vault envelope copied from exFAT holds them as regular files).
- Lifecycle records no longer invalidate their own archive: `.film-editor/` is snapshotted to a versioned, verified
  `<archive> — Lifecycle Records/<time>` envelope before Local cleanup and Archived; the guard matches records against
  it, and Archived moves the local records to the Trash after a final snapshot (`lifecycle.py`, tests).
- `vault.py reclaim-plan|reclaim-apply --hash-journal FILE`: reuse the verification's digests for files unchanged since
  (device, inode, size, mtime, ctime) instead of re-hashing a whole production twice more; apply still re-checks each
  file's signature against the plan before it moves.
- Director authorizations in the lifecycle record: `lifecycle.py authorize|authorizations` — scoped to an operation and
  exact subjects, optionally bound to files by SHA-256 (invalidated when they change), consumed when done, read by every
  harness. `native_retention.py` removes sequences named in an active `remove-sequences` authorization when they are
  unverified builds older than the newest verified version; every other protection still applies.

## 1.32.0 — 2026-12-11

Release notes: [docs/releases/1.32.0.md](docs/releases/1.32.0.md).

### Added

- An expressive 2D performance renderer, `scripts/performance2d` (#102 animation route, #50 technique), ported from unmerged branches and reviewed for publication. It acts layered cut-out characters from approved SVG masters: spring-timed key poses with anticipation and overlap, volume-preserving squash, bend and smear, eye acting and listening, voice-driven lip sync and beats, exposure on twos, line boil and an ffmpeg delivery path. Characters can grow elastic arms with mitten or articulated hands, bend a neck into an S-curve, smile with the eyes, travel with varied hops, scoots, lean-walks and spins (`locomotion`), and play named poses and actions from JSON performance libraries (`library`). `stretch_limits` caps squash, stretch and smear together, and `screen_point` follows root squash and smear. A painterly finish adds brush ink, painted washes and a drawn eye with lid, lashes and catchlight; the text op loads `.ttf` and `.otf` fonts from a file. Guidance is in `references/expressive-2d-animation.md`; the output stays `experimental`. Every ffmpeg call in `encode.py` and `audio.py` runs with `-nostdin` and a timeout, and the streaming encoder's final wait is bounded, so a stuck ffmpeg cannot hang a render.
- Optional Python extras, declared in one place (`scripts/optional_extras.py`): skia-python and NumPy, both BSD-3-Clause and recorded in `LICENSES/registry.json`. They are never imported at module load. Raster rendering in `performance2d` and `episode_rituals` asks for them on demand, and a missing one refuses with the install command (`python3 -m pip install skia-python numpy`, in the production's virtual environment) instead of an ImportError. SVG output, voice analysis and everything else run on the standard library. `splice.py doctor` and `python3 scripts/optional_extras.py` list the extras as optional with their status. `docs/getting-started.md` explains how to install them.
- `tests/test_performance2d.py` and `tests/test_optional_extras.py` run on synthetic inputs with or without the extras. The second proves that the core imports and works without site-packages. CI runs both without the extras, then again with pinned extras in an isolated venv.

- `references/backends/kdenlive-mlt.json` records the tested Kdenlive/MLT versions, the minimum supported MLT (7.43.0, from Kdenlive 26.08.3) and a GUI caveat on MLT 7.43.0: keep audio track balance centred, because an enabled track panner crashes it. GUI editing is marked partial: rebuild rather than save from the GUI. A dependency's `versions` record makes `backend_plan.py discover --versions` and `splice.py doctor --deep` warn about a too-old or known-bad version (one that breaks the generated project or its render) and show a caveat as a NOTE. `independent_build.py check --project` warns that a Kdenlive project written before 1.32 (an enabled track panner or a non-zero track level) needs a rebuild. `tests/test_kdenlive_compat.py` covers these.

### Fixed

- Photoshop smart-object layouts (`adobe_ps_layout.py`, #50): the first native run, on Photoshop 28.0, found two faults, and both are fixed. First, the recipe placed photographs with the string event `placeEmbedded`, which Photoshop 28 refuses ("The command <unknown> is not currently available"), so no layout could be built. It now uses the Place event (`Plc `), which embeds the same Smart Object. Second, Color Halftone ran while the new frame mask was the target channel. It halftoned the mask destructively, giving dots along the frame edge, and left no Smart Filter. The recipe now targets the Smart Object's composite channel first, so the halftone is a re-editable Smart Filter. With both fixes, a thumbnail with two CC0 photographs was built, saved, reopened and read back as `native-verified` (two masked Smart Objects, two clipped adjustments, Smart Filters `[1, 0]`, three text layers). A headline edit then survived save, close and reopen. The recipe stays experimental: the portrait and story templates have not been run natively.
- Photoshop builders leave no state behind on failure (#50). Before, the generated JSX of `adobe_ps_layout.py` kept the document it had created open after a failed build. The editorial cover (`adobe_ps.py`), collage, editorial photo cover and subject builders did the same. Now each `catch` records the local error file, then closes the document that build created with `SaveOptions.DONOTSAVECHANGES`, then rethrows. Isolated input copies are still closed in `finally`, and user documents are never touched. Tests check that each builder's generated catch closes its document without saving before it rethrows.

- Retention no longer mistakes macOS AppleDouble companions for production files (#67). On exFAT, FAT and network volumes macOS writes `._<name>` beside each file. A native acceptance run on an exFAT disposable production found two effects. `native_retention.py` read `._<sequence>.jsonl` as an unreadable build journal and kept every sequence as an interrupted build. `retention.py plan` read the `._` copy of the pre-retention `.prproj` backup as an unreadable Premiere project and held nothing. `storage.is_appledouble`, which `cleanup` also uses, now recognises a companion by its `._` name and the AppleDouble magic together. The build-journal scan, `cleanup.project_classes`, `cleanup.project_files` and `storage.prproj_files` skip only those files. `storage.prproj_files` feeds the storage reference scans and portability. Any other unreadable journal or project still blocks retention.
- The guided Export QA no longer crashes on exFAT (#63, native acceptance 2026-12-11). Moving `verify_export.py`'s frame sidecars out of the private staging folder also moved each file's AppleDouble `._` companion, and the loop then failed with FileNotFoundError on the companion it had already listed. The companions are now skipped.

- The picture presence check now sees media that Premiere reports offline (#53). Native acceptance on Premiere 26.5.3 showed that an offline picture's timeline record and `get_clip_info` carry no offline field at all. Only `get_project_items` and `get_project_item_info` report `offline: true`. `media_presence.check_timeline` therefore passed a picture whose media had gone offline after import. The builder now passes the offline project-item IDs from one recursive `get_project_items` to the check, at checkpoints and at the final readback. `media_presence.py timeline` takes `--items ITEMS.json` for the same purpose. The fake connector gains `FAKE_ITEM_OFFLINE`, which reproduces the native shape. `offline_item_ids` walks the whole listing, flat or nested, so it also finds an offline item inside a bin's `children` or `items` at any depth (fail closed).
- A session can now release its own Adobe operation lease after an uncertain failure: `session.py recover --app after-effects|photoshop --release-own --generation TOKEN`. Until now, an `uncertain` lease held by the session itself had no safe way out, and a manual `rm` was forbidden. The command releases only when all of these hold:
  - The holder matches exactly (pid, pid_started, account, config_dir, workstation, plus harness and thread) and the lease's generation token matches.
  - A non-blocking grab of `<app>.operation.lock` succeeds.
  - The lease is `uncertain` and its recorded cause shows osascript returned.
  - The application is not running, or a read-only idle probe (`adobe_common.idle_probe`, which sends the application a read-only query and runs no script) finds it idle.

  The lease is compared and deleted under both locks. An append-only receipt goes to `leases/recoveries.jsonl` first, with the generation, cause, probe result and output listing. Every other case refuses with its reason and changes nothing. A foreign holder is never released, and nothing is released after a timeout or an unknown return. To support this, `adobe_common.application_operation` now records the failure's `cause` on the uncertain lease: the error and how each osascript call ended, with its exit code and stderr. A call counts as `returned` only when it definitely completed. An AppleEvent timeout (-1712), or a nonzero exit with no definite error number, counts as `timeout`. A call never seen to return counts as unknown. `recover --app` shows the release command for your own uncertain lease.

- `cache_watch.py report` says where Premiere's caches really are (#53, native acceptance step 12). On this workstation the internal `Media Cache`, `Media Cache Files` and `Peak Files` folders are symlinks to an external scratch drive. The report listed them under the internal path. Each cache is now measured once at its resolved location, shown as `resolved`. The caches under the storage policy's `paths.media_cache` are measured too, as is Premiere's internal `Common/Metadata Cache`.

- Kdenlive projects from the independent route no longer crash Kdenlive 26.08.3 (Refs #115). The audio tracks' mixer `volume` and `panner` filters are now written the way Kdenlive writes a neutral track: 0 dB, centred and disabled. An enabled track `panner` made Kdenlive 26.08.3 (MLT 7.43.0) crash with SIGSEGV in `mlt_frame_get_audio` within about 25 s of opening the project, in 3 of 3 runs. The old `level` of 1 was also +1 dB on every audio track, because MLT reads `level` in dB, so headless renders of rebuilt projects are 1 dB quieter on those tracks.

- A native build refused before it sent anything, for example by the media preflight on a progressive JPEG, no longer blocks a re-run under the same name (#53, native acceptance step 11). The refused run had left a journal holding only `start` and `halt`. Its own recipe, re-running with `--working-copies`, was then refused as "an earlier run was interrupted", and `--resume` was refused for want of a build plan. Only a version bump got past it. A journal that records no mutation is now set aside like a finished one.
- `BOUNDARY_WORDS` recognises the connector's native refusal of a Volume key past the clip end, `Time 2.5s is outside the clip` (#53, native acceptance step 5). Natively a key exactly at the clip's start or end is accepted.

- `portability.py` no longer counts Premiere's own cache files as media (#53, native acceptance step 13). A saved Premiere 26.5.3 project names its peak and conformed-audio files (`PeakFilePath`, `ConformedAudioPath`, `… 48000.pek` under `~/Library/…/Peak Files`). The audit therefore reported a relinked, fully self-contained production as not portable, and a missing cache file could enter a relink plan and distort the inferred prefix. They are now counted apart as `cache_references` and kept out of the audit, the manifest and the relink plan.

### Known limits

- On one synthetic fixture, a generated project opened, played, saved, reopened cold and played again in Kdenlive 26.08.3 without a crash. A GUI save still changes the film: Kdenlive hides camera sound on video tracks, rewrites the dissolve and adds a frame. Moving an audio track's balance in Kdenlive 26.08.3 still crashes it.

## 1.31.0 — 2026-12-11

Release notes: [docs/releases/1.31.0.md](docs/releases/1.31.0.md).

### Added

- Guided independent retention can apply in Autopilot once its dependencies are proven (#63, #67). At export QA, `handoff.independent_retention_proof` requires the storage engine to report no dependency blocker or missing media. It requires every guided edition's editable project (the `.kdenlive`, or FableCut's editor project instead of its `plan.json`) to be inventoried with `independent_inventory.py` and its build receipt to be on disk. No candidate may be an editable project, editable source, build receipt, delivery reference or something the latest, rollback, final or delivered edition relies on, and the hold manifest must be readable. The hold then moves only the candidates the proof checked, by path and SHA-256 (`retention.py` `hold_superseded(only=...)`), and stays reversible. Director and Expert record the proof and hold nothing. `splice.py status` says when the dependencies were verified.
- `tests/test_handoff_native_route.py` covers the guided native Premiere route after Build: review bound to the finished export, the revision decision, export QA with the real verifier, a definitive delivery naming the verified `.prproj`, the final approval and a re-verified archive. It also covers the refusals for a re-exported master and a delivery naming another project. Generated media and stand-in operator receipts are used, so this is not native acceptance.
- Animation Studio tooling (#102), ported from unmerged branches and reviewed for publication. It covers the voice identity registry, proxy take screening and dialogue assembly with animation cues (`voice_identity.py`, `voice_screen.py`, `dialogue_assemble.py`), spoken-claim badges (`spoken_citations.py`), plate registration (`plate_registration.py`), Pencil2D exposure packaging (`pencil2d_exposures.py`) and acting comparison controls (`performance_compare.py`). It adds guidance on voice casting, character acting, creative quality gates and tool research.
- `scripts/animation_gates.py` measures the Animation Studio gates without passing them. It converts Rhubarb JSON into editable mouth keys. It reports lip-sync offsets for named closures and releases against person-marked audio targets, aiming for ±1 frame with ±2 frames as the hard limit. It checks clean-copy revision isolation by decoded frame hashes and tallies brief-blind viewer answers bound to the exact revision digest.
- `scripts/commission.py` adds a local commission boundary for delegated animation work (#102 phases 5 and 6). It records a manifest with the brief digest, pinned dependencies, deliverable types, budget and operations, plus an authority record for reviewers, takeover, delivery and publication. Each revision is one job. A takeover needs the authority's permission and a claim with no heartbeat for `retry.stall_seconds`. Claims, commits, revisions and deliveries can be replayed safely. Status publication is idempotent with monotonic versions and recovers from an interruption between commit and publication. Delivery refuses stale approvals, undeclared inputs, a lost or replaced root and destinations beyond scope, and verifies delivered files by digest, removing a mismatched copy. A reopen check covers earlier revisions after an asset upgrade, and cleanup and retention `purge` protect every path a commission references.
- Creative Lab (#50): `scripts/style_looks.py` renders the signature surfaces five styles name but the kit cannot draw, as independent ffmpeg passes over stills and clips: riso (two halftone spot-ink plates, misregistered, overprinted on paper), pixel (an indexed framebuffer in the palette set, Bayer dither, 12 fps steps), crt and ascii-crt (afterglow, bloom, aperture mask, scanlines, curvature; a built-in 5x7 glyph density grid), light-table (a backlit transparency with a travelling loupe) and popup (a card hinged on the fold, rising with perspective, shadow and depth of field). Risograph, ascii-crt, pixel-rpg, archive-light-table and paper-popup name their look; `creative_styles.py frames` applies it to the style frames. The styles stay experimental until the director accepts the rendered looks.
- A textured dissolve exit: `dissolve` in the lifecycle vocabulary (8-14 frames, long ease tail, cleared before the exit ends) and the renderer's `animate.dissolve`, which eats any layer away through a fixed noise texture.
- Maps: a delayed-bearing orbit (`orbit` on `globe_zoom` and `region_highlight`: 8-35 degrees, starting a quarter to two fifths into the arrival push), with billboard labels that stay upright and rasters drawn past the frame under a roll; `route_map` refuses it. The `border_double` treatment option draws the archival double stroke, a thin feathered companion inside the subject's border.
- Sound: a `whoosh` synth category (any length, loudest at 54 %); `sound_plan.py gesture` plans a whoosh sized by the gesture with `prepare`, `cross` and `release` markers on the visual speed peak and a separate impact where the motion stops, shortened so tails clear the next sound; `sound_plan.py check` refuses an envelope whose tail overruns, whose peak misses its cross or that peaks on an impact.
- `av_timeline.py lead` keys picture 2-3 frames ahead of its sounds; `lead-check` reports visual hits that land late or early.
- A comic page layout: `photo_stack` layout `comic` sets 2-6 pictures as panels in tiers inside title-safe, a gutter apart, read in order one per beat, with narration captions, speech balloons whose tails point at the speaker (never over them) and sound words; lettering that does not fit is refused.
- Procedural backdrops: `scripts/backdrops.py` and content `backdrop` put a seeded moving ground (gradient, blobs, halftone, sunburst, grid, stripes) from the palette under an opaque graphic, frame-identical for one seed, its strength capped so the type keeps 4.5:1 contrast; `backdrop.json` regenerates it.
- `style_looks.py`: every ffmpeg call has an explicit frame count and a timeout, and every overlay ends with its shortest input, so no look can leave ffmpeg running.
- Eight Creative Lab recipes for these techniques; `tests/test_comic_backdrops.py`, `tests/test_style_looks.py` and `tests/test_creative_wave2b.py` (synthetic and generated media; renders on macOS).

## 1.30.0 — 2026-12-10

Release notes: [docs/releases/1.30.0.md](docs/releases/1.30.0.md).

### Added

- `native_build.py --resume --repair --middle-slot` (#53, experimental): a guarded repair of a missing or mismatched clip with later same-lane neighbours. It refuses before sending anything unless every clip has one ID, the sequence duration is reported, a verified save is possible and the later neighbours are this build's own placements. After a verified save it removes with `ripple:false`, places, and re-reads the whole timeline after each step; a changed neighbour, an extra clip or a changed sequence duration stops without saving and names the save to reopen. Tested with the fake connector, which now simulates the observed duration drop (`FAKE_DURATION_DROP`). Native acceptance is still open.
- Temporary build sequences leave the project only by build-journal ownership (#67). A surgical update journals the checkpoint copy it creates (`temp-sequence`). `native_retention.py` removes such a sequence only when exactly one build journal at rest recorded it under its current ID and name, and only with its own removed build sequence, deleting the temporary sequence first. A user's sequence, another build's sequence and any unproven claim are kept and reported. Without `delete_inactive_sequence` they are reported only. Tested with the fake connector; native acceptance is still open.
- `scripts/title_hold.py` measures each title on the decoded export: the first fully readable frame, the exit start, the readable hold and the exit's shape. It compares the hold with the `motion_lifecycle` reading time. `story_review.py qa --export FILE` runs it on every placed title of the plan and reports pass or fail per title with the numbers. A title whose hold cannot be measured, or whose word count is unknown (from `words` or `text`), fails rather than passing. A cold-open title is measured from frame 0, and the search never reaches into a neighbouring title in the same box. It replaces the test helper `tests/title_exit_check.py` (#113).
- Text behind a subject in a vertical frame has its own readability threshold: 55 % of the text in front of the subject (warned under 65 %), against 35 % (50 %) in a horizontal one. `type_behind` uses it, its manifest records the threshold applied, and `qa --export` checks a title's `readable_share` against it (#50).
- `working_copy.py` makes compatible working copies of pictures that `media_presence.py preflight` refuses (progressive, CMYK, 12-bit or lossless JPEG, or a picture under the wrong extension). Each copy is a baseline RGB JPEG or a PNG with EXIF orientation applied, and its dimensions are checked against the original. Provenance is recorded through `intent.py lineage`, which now also takes `--tool` and `--parameters`. Identical source bytes are converted only once. A copy is labelled `decoder-compatible` until an operator's native import record for its exact bytes makes it `adobe-verified`. `preflight --project ROOT [--make-copies]` offers, makes and uses the copies. A CMYK JPEG with an embedded ICC profile is converted through that profile (sips, macOS) or refused, and every copy must decode strictly at the expected size. Lineage records `colour_conversion`. With `--working-copies` (opt-in; by default the build still refuses and names the option), `native_build.py` places the copy, never changes the original, journals each substitution before any import and lists the copies in its report. Experimental: checked offline only, not yet imported natively (#114).
- `fact_check.py scan --catalog CATALOG | --project ROOT` reads a still's capture time and GPS from its `media_catalog` record: Photos' own values, or the still's EXIF, which `media_catalog.py discover --source fs` now stores in `meta.exif` and `lat`/`lon`. A file missing from the catalogue falls back to its own EXIF, then to ffprobe. Each source records which evidence it came from (#114).

## 1.29.0 — 2026-12-10

Includes 1.28.0, which was merged but never tagged. Release notes: [docs/releases/1.29.0.md](docs/releases/1.29.0.md).

### Added

- `tools/worktrees.py`, a maintainer tool for the engineering worktree lifecycle: `list` shows every worktree with its state (ACTIVE, RETIREABLE, KEEP, MISSING) and exits 3 over budget or for any worktree in a temporary directory; `allocate` creates worktrees only under the managed root with an owner record; `retire` (dry run by default) removes only clean, preserved, idle worktrees with plain `git worktree remove` and writes a receipt; `prune` forgets only registrations whose directory is gone. CONTRIBUTING gains the matching closeout and location rules.
- A `scratch` role in `storage-roots.json` for job scratch. A configured scratch root that is unavailable refuses the job instead of falling back to `$TMPDIR` on the internal disk.
- `splice.py doctor` says where job scratch goes and warns when it is on the internal disk. It flags configured storage paths that are missing. With `--deep` it suggests the new path when a volume was renamed but kept its UUID. It also counts the skill checkout's prunable and temporary git worktrees and prints the review commands. Nothing is pruned or rewritten.
- `install_currency.py` reports a dirty or untagged installed checkout as `UNVALIDATED`. This is a warning only: the verdict and exit code are unchanged.
- The publication scan loads a private denylist from `SPLICE87_PRIVATE_DENYLIST`, `FILM_EDITOR_PRIVATE_DENYLIST`, or `~/.splice87/private-denylist.txt` when present. A synthetic example is in `assets/templates/private-denylist.example.txt`. The scan also refuses hard-coded `/Volumes/<Name>` paths other than generic placeholders.
- Per-production provenance for user-supplied analysis models, under the same policy as system fonts (#72). Transcription records the whisper/ggml model's file name, size and SHA-256 with its declared source and licence, else "user-supplied, unverified". The VLM client records the endpoint's `scheme://host:port` and the model id the server reported, without credentials. The build's provenance block lists them under `models`. A transcript whose model was never recorded warns by default, like a system font, and `--require-provenance` refuses it; `model_provenance.py declare --model` or `--file --sha256` records the model behind older transcripts. The registry entries `whisper-models` and `local-vlm-server` stay unverified.

## 1.28.0

- Add an optional Blender Grease Pencil validation pilot with editable native fixtures, exact alpha and timing checks, bounded rendering and recoverable frame checkpoints.
- Protect Premiere retention when the connector cannot atomically verify an inactive deletion target. Capture native parity diagnostics on an explicitly selected filesystem when the production volume cannot publish evidence atomically.
- Preserve signed After Effects creation evidence across reopen and close. Check a registered photo composite against the requested pivot, and compare the decoded audio and default mix before carrying forward a picture-only review.
- Keep guided Delivery bound to fresh export QA. Add reusable character performance, voice casting, editorial boundary, portrait composition and listening guidance.

## 1.27.0 — 2026-12-08

### Added

- Reserve pending delegated work or retry a settled attempt with an explicitly chosen model from the current Codex or Claude Code routing snapshot. The ledger records the preferred route, substitution reason and requested settings separately from observed settings.
- Prepare and compare captured Premiere clip readback offline for disposable native acceptance. The fake connector now covers an unreported one-frame residual after still placement.

### Fixed

- Before purging held media, recheck current version approvals, delivery records and references in saved Premiere projects. A missing main project or unreadable dependencies block purge.

## 1.26.1 — 2026-12-08

### Changed

- Adopt the Cold Splice identity across the README, brand guide, studio catalogue and portable creative checkpoint boards.
- Review picture-and-sound studies before full assembly and sample chapters in each rendered edition before picture lock.

### Fixed

- Premiere final readback keeps strict digest verification for sources that declare a digest. In noncanonical plans, path-only inputs can be verified against their exact online path in the same build.
- File retention refuses to hold or purge when known independent edit projects have an unverified dependency inventory, including alongside a Premiere project.

## 1.26.0 — 2026-12-08

### Added

- Documentary checkpoints check selected footage windows and record blockers across four discovery channels. The same command can assemble a private, versioned HTML board with the proof and playable source excerpts.
- A reusable illustrated visit stamp ships with a fictional template and a macOS alpha PNG renderer.
- Map and footage hand-offs bind to a verified marker and can return to it after holding the footage. The transition selector requires matching verified place names.
- The guided studio hand-off checks structured brief requirements against the current plan and binds approvals to the checked inputs.
- Document primary-source licence evidence for optional Adobe apps, Apple system frameworks, OpenStreetMap, llama.cpp and the named upstream Whisper and Silero ggml defaults. Local files of unknown origin and user-selected prerequisites still need individual provenance.
- Trace which Benchmark 001 measurements support the hybrid backend decision and record the limits of historical call estimates and export-job observations.

### Changed

- Native Autopilot checkpoints report proposed retention until the connector's delete-time protection passes disposable Premiere acceptance. The authorized, bounded apply path remains available.
- **Exit-code change:** `build_receipt.py run` now exits 69 (sysexits `EX_UNAVAILABLE`) when its gate fails closed with `sweep_unavailable` (the process list cannot be read on two consecutive polls, for example in a sandbox that refuses `ps`). It exited 127 for this, the same code as a command that cannot start. 75 (gate timeout) and 127 (command cannot start) are unchanged; the gate record's `outcome` and `reason` are unchanged. Nothing in the skill's scripts or tests read 127 for this case; wrappers outside the repository that treated 127 as "gate refused" must also accept 69.
- With `--conform off`, `intent.render_receipt_note` says plainly that the source-conform readback did not run and the boundary pictures and sound were not checked, instead of the generic successful-render note.

### Fixed

- Source conform readback treats neutral transform values as absent: scale 1 (or 100 %), offset, position, rotation and crop 0, opacity 100 %, however written (a number, a percentage string, a list or an x/y mapping). A clip with only neutral values is verified instead of being downgraded to `unverified` for "declaring" a transform. A zero scale or opacity is a real change and still counts, and `offset` and `rotation` are now recognised as transform keys.
- Catalogue-managed Photos fetches stop when the destination directory changes or disappears. The same batch can resume after the working volume is restored.
- Native build readback pins the expected project path. Targeted repair refuses a later neighbour that a clamped overwrite could damage, and native retention refuses an unrecognized active sequence.
- Installer status shows an explicit data-home override even when the legacy data path is linked to the default.

## 1.25.0 — 2026-12-08

### Added

- Orchestration hand-off (issue #63 increment 04), synthetic-tested only: `splice.py run` takes `editing/brief.json` through preflight, discovery, creative direction (style library), plan, build, review, revision, export QA, delivery and archive on the independent route, calling the existing scripts and the session task ledger (`handoff-<phase>` tasks, new `scripts/handoff.py`). It runs, or with `--dry-run` only reports, the next phase and stops at the mode's approval points (Autopilot: one approval point, the final film, but it still stops for the independent review, the director's decision on the master, the delivery package and the archive folder; Director: also the creative direction and the rough cut; Expert: every point); `splice.py approve` and `splice.py revise` record the director's decisions bound to the artifact they cover. A phase is done only on live evidence recomputed from the files, never inferred from the ledger, a later phase or a file existing. An interrupted phase is reclaimed and resumed from the ledger without repeating finished discovery or planning; an interrupted independent build keeps its partial folder and is rebuilt into a new one. After the final film is approved it archives to a local folder the director names (`--archive-to`, the existing `cleanup.py archive-products` re-hashed against its manifest); no drive is chosen and nothing is deleted. The native Premiere build is reported, never run from here.
- `splice.py status` shows the file-retention checkpoint of the hand-off (last trigger, version, mode, candidates, held, and why everything was kept) next to the native retention run. On the independent route the #67 guard cannot trace references without a Premiere project and keeps everything; that is reported, not hidden.
- `delivery.py check` accepts `editable_project` in place of `premiere_project` only for a production whose recorded backend (`editing/backend.json`) is `kdenlive-mlt`, and only as a regular `.kdenlive` file with an `<mlt>` root that a recorded independent build staged, so an independent-route package can be definitive. A Premiere production still needs its `.prproj`.
- Review fixes for the hand-off: the `final` and `platform-versions` approvals cover the sha256 of every file the delivery package names, and `approve --confirm FINGERPRINT` binds an approval to the artifact the director was shown; the native route reports its build as not handled (an exported file is never a build) and every act blocks, before any lifecycle change, when no master is recorded; ledger phases are recorded on their real output (`session.py task done` refuses without it) and stay open while their approval is owed; one `run` per production (run lock); a director's `art-direction.json` is never overwritten; review-record history is never overwritten; `audio_qa.py` findings are advisory in export QA; a lower mode answered mid-production keeps the strictest approval points until the director approves the brief; `status` and `run` compare the archive's manifest with the recorded sha256 (only the archive phase re-hashes every file); `versions.json` `final` is set before the archive; Autopilot's wording says it still stops for the review, the director's decision, the delivery package and the archive folder.
- Source conform and the hand-off (rebased on the source conform work): the melt stand-in of the e2e now renders the project's real clip ranges (ffmpeg trim, scale and concat of the producers' in and out points, with the source's own sound), so the export readback finds the right pictures; `--conform off` is not used. `act_plan` runs `independent_build.py check --sources`, so conform refusals surface at plan time with their reasons and alternatives; the first assembly keeps the exact source rate (30000/1001, never 30/1) and speaks in frames; a build that independent_build reports as synthetic-tested because boundaries are unverified is reported with its unverified count and is not taken for a master; `splice.py run --conform-spec FILE` carries the director's conform confirmations to the plan check and the build.
- `delivery.py check` accepts an editable `.kdenlive` only as the project of the recorded build that rendered the package's master (result files under `.film-editor/independent/artifacts` only, no symlink out, the master's sha256 matches the result's output, a timeline with clips over the production's media). A stub, an empty project, an earlier version's timeline or a planted pointer no longer passes.
- The hand-off reads a build record's `outcome` (what the run did: render-validated, synthetic-tested, failed) to decide, and its `status` only as the claim, capped by the backend's capability record; a lower status is reported as "capped by the backend's capability record", never blamed on unverified boundaries. The e2e starts each session under a real process named `codex` (a perl wrapper) instead of patching `session.harness_ancestor`, so the build's own children identify the harness the same way.
- Small fixes: `approve --confirm` takes exactly the 12-hex-character fingerprint; a FableCut build is recorded in the ledger on its own result record (its master may be `.mp4`, `.mov` or `.m4v`); the cheap archive check says "manifest matches" and only the archive phase says "re-verified"; the run-lock refusal shows the holder's command line when its start time is unknown; the ledger's reuse of an output that predates a phase is the hand-off's own waiver of the freshness check, noted in the ledger.
- `tests/test_handoff.py` (sandbox-safe rules) and `tests/test_handoff_e2e.py` (idea to archive with tiny ffmpeg testsrc/sine media, a killed render and resume, a revision round, a recoverability check and an assertion that no phase is done without evidence; `SPLICE87_E2E_REAL_MELT=/path/to/melt` runs the same story with a real melt, opt-in and by hand), registered in `.github/workflows/validate.yml`. The e2e uses `tests/fixtures/melt_standin.py` in place of `melt`: it parses the real MLT project the adapter wrote and draws a synthetic picture and tone of the same size and length, so the Kdenlive/MLT project writing and readback are real and the MLT render itself is not exercised.
- Native Premiere sequence retention (issue #67), fake-connector-tested only, no native run yet. `native_retention.py plan|apply|status|recover` removes obsolete version sequences from the project at validated checkpoints: after a build that passed readback and was saved (`native_build.py`) and after a review export that passed QA (`native_finish.py`). Director and Expert modes report; Autopilot applies; `--retention off|report|apply|auto` overrides. One version authority (`storage_plan.retention_kept`) plus the latest and one verified rollback per film and per deliverable format; unknown, ambiguous, unversioned, nested, active, approved and in-flight sequences are kept and reported. An apply runs under the lease after a verified save and a hash-verified copy of the project, deletes through the connector one sequence at a time (journaled intent and done, interrupted removals reconciled, bounded to 25), saves, and reads back the kept sequences and their media.
- The same checkpoint then moves superseded files (review exports, graphics versions, build artifacts) through the existing retention engine and its reversible store (`retention.checkpoint`, restore with `retention.py restore`), only after a clean native step. Nothing is deleted at a checkpoint.
- Native retention honours the storage pause and mount guards, journals every run (`audit` records in `.film-editor/retention/native.jsonl`), and `splice.py status` shows the last run and its files. `native_retention.py recover` verifies the pre-retention project copy and proves a restored sequence from the saved live project.
- Review fixes for native retention: an unreadable, oversized, symlinked or unknown-format `exports/delivery.json` (or an unreadable creative review file) is a blocker, not an empty record, in the native step and in `storage_plan` alike (`delivery_problem`); an active sequence the connector does not report is a blocker, checked before every deletion; one interrupted apply no longer blocks every later run (new builds are allowed, media of kept sequences is compared with the copy before any save, `native_retention.py conclude` records an inspection); the build's and the export's exit codes stay their own (retention is reported, a guard that keeps everything is a no-op, `native_finish --retention apply` needs `--save`); `cleanup.py` protects `.film-editor/retention/` and `native_retention.py prune` is the only, window-gated way to delete a pre-retention copy; no record is written into a storage that is not trustworthy; a production with more than one main project is a blocker; the checkpoint uses the build's memory limits.
- Second review round for native retention: `prune` deletes the whole run folder, dates a copy by its run id and manifest (not file times), matches sequences by ID and name and skips a manifest that names another run; `conclude` re-checks the leases, needs `--director-confirmed` (and, in Autopilot, `--director-note`) and records the sequences held by the copy so `prune` keeps it as their sole copy; `splice.py status` prints a `BLOCKED:` line with the restore command when the last run failed after removing sequences; a folder or record the engines refuse to read ends the run as `refused` with an audit record; the one-main-project blocker reuses cleanup's classification and names the files; the fake connector never reuses a sequence ID, and step 15 of the native acceptance plan asks the same of the real connector.
- `native_retention.py prune --include-sole-copies --yes`, the one command that gives up the only copy of removed sequences, is gated like `conclude`: verified project and Premiere leases, `--director-confirmed`, and the director's own words (`--director-note`) in Autopilot. Every applied prune passes the storage guard.
- `native_build.save_and_verify` is the one verified-save proof, shared by checkpoints and retention. `native_finish.py` records the exported sequence's identity in its QA sidecar, which `retention.py validate` binds per format.
- Independent builds conform every video clip's source range from the decoded stream (`scripts/source_conform.py`, extending the `source-window` evidence). Stream origins and a separate audio start are measured, variable and mixed-rate sources map slot by slot, a trim between pictures or a retimed range is refused with evidence, and an intentional cross-shot excerpt needs a recorded reason in `--conform-spec`. A clip whose source needs it is built from a checked constant-rate segment with exact pictures and audio samples. After `--render` the export is read back for the first and last intended picture of each clip and the audio offset, and a mismatch fails the build. `--conform off` is recorded, not silent. Status: `synthetic-tested` and `render-validated` on generated media with the real MLT 7.43 (a VFR fixture whose raw MLT export leaked the adjacent shot's picture now delivers exactly the intended pictures); no real footage, FableCut, native or listening evidence.
- Carry one status vocabulary (`researched` to `production-proven`) in every capability record, backend selection record and build or render receipt. It is defined once in code and validated. Unknown values are refused. A record with no status loads at the lowest status and is never upgraded; a build is never stronger than what its run proved or than its backend's manifest.
- Add a machine-readable licence and provenance registry (`LICENSES/registry.json`, `scripts/licences.py check`). The check fails when a backend dependency, bundled asset or font has no entry. Entries that could not be verified are marked `unverified`. Per-production build receipts now record each asset's source, licence and provenance.
- Add a `safety` contract to every backend manifest: lease, checkpoint, readback and retention, each with its own status. FableCut and Kdenlive/MLT builds hold a project-only lease through the existing session leases, with zombie-aware recovery. Premiere keeps its application leases. `plan` reports the leases and the weakest safety status.
- Guard against tests taking real leases: lease and index writes refuse the real home under test.
- Allow the documented hybrid workflow on one production: a FableCut production records `renderers: ["kdenlive-mlt"]`, so Kdenlive/MLT may render it (`build --render`, `check --render`) without a backend change. An MLT build that is not rendering stays a refused migration.
- Refuse to bundle anything with an unknown or non-redistributable licence: `licences.py check` requires a verified or documented licence on the redistributable list for every `bundled` entry (CC-BY also needs its attribution).
- Map treatment option `sub_scale` (0.4..1.5, default 1) scales only the sub-lines of place labels, and route-map content `region_label_dy` (-0.3..0.3 of the frame height, validated; warns when the name leaves the frame or lands on another label) slides a highlighted region's name; both serve type hierarchy and marker room in tall frames.
- `study_compose.py` video `scrim` timing: `from_s`, `to_s` and `ramp_s` (the scrim is only there while the type is, with eased ends; refused when the window is outside the clip or shorter than two ramps), documented in `references/motion-vocabulary.md`.
- `commons_fetch.py` refuses a fetch or adopt target that already exists or is a symlink (adopt writes through an exclusive temp file and a rename), matches licences only in their known forms, and removes the empty fetch folder after a refused fetch; `study_compose.py --no-video` marks its output "unmastered"; the handoff warns when `labels_out_s` starts the labels' fade before they finish revealing.
- Map treatment option `label_scale` (0.5..3, default 1): multiplies the label size a treatment chose, for place names, their sub-lines and the region names a highlight draws (multiplied by `label_scale` alone, so an explicit 1 is the same as leaving the option out in 9:16 too). Range-checked and recorded like the other options.
- `map_window` handoff: `labels_out_s` (the map's text is gone before the iris opens, default 0.5 s), `rim` (the stroked ring on the iris edge is now off unless asked for) and `drift_px` (a slow slide of the map under the iris; the hole's centre carries the same slide so it stays on the marker). Map treatment option `glow_intensity`.
- `motion_kit.py style --no-history`: skips the style history in the data home (no read, no append, so no identical-style refusal). `style` otherwise appends a line to `style-history.jsonl` on every run; the docs now say so.
- `audio_duck.py --hold-through` and `measure --depth-db`; `commons_fetch.py` hardening (restrictions, sha1, host allow-list, streamed byte cap, fresh subfolder, `--allow-over-limit`); `study_compose.py` masters through `audio_master.py`. `audio_duck.py`, `study_compose.py` and `commons_fetch.py` are labelled **experimental**: render-validated at most, no native claim, never routed by `backend_plan`. `audio_duck.py` is the canonical ducking home; `ffmpeg-composite` lists `study-compose` as a short-study op only.
- `map_window` can hand a map off to footage (`handoff`): a window opens on the anchor place's own marker, grows until the frame is footage and the map is gone, with an optional soft edge. Capability label: render-validated on one study (real Natural Earth, a real clip) and synthetic fixtures; not native.
- `audio_duck.py`: dialogue-driven ducking automation. It finds voice regions in a dialogue stem, builds a deterministic raised-cosine gain envelope (attack before the first syllable, hold, release), applies it and measures the depth actually achieved under each phrase and the unity outside the dips.
- `study_compose.py`: an ffmpeg compositor for short studies (footage, kit overlays, J/L split edits in whole frames, role stems with dialogue ducking, mastering to a target with a true-peak ceiling), a cut-frame verifier on the decoded export and labelled contact sheets. Writes a record of every placement in frames.
- Map treatments accept whitelisted options (`treatment_options`, `style --map-option`): highlight, border, glow, graticule and relief tuning, range-checked and recorded in the manifest.
- `study_compose.py` video `scrim`: a black gradient under type on footage, whose strength and start are in the record.
- `map_window` handoff `ease` (default an in-out bezier): the style's `enter` curve front-loaded the iris so it filled the frame in about half its declared time.
- `type_behind` accepts `faces: "none"` for an object subject (a building, a ship): no face region is assumed and the manifest says so; detected faces still count.
- `audio_duck.py levels`: windowed RMS of any file, as evidence for a sound bridge or a duck.
- `commons_fetch.py adopt`: copies files from a fixture set after checking their sha256 against the fixture's own `PROVENANCE.json`, and carries the records over.
- `commons_fetch.py`: fetches Wikimedia Commons media only after reading CC0 or public domain from the live file page, and records url, licence, author, sha256 and date in `PROVENANCE.json`.

### Fixed

- Source conform readback: a plain clip whose export picture resembles nothing in the source (a late, early or other-shot window, a black frame) now fails instead of reading as unverified; `unverified` is kept for look-alike neighbours and clips that declare a transform, blend or effect. `intent.py` no longer calls a render receipt successful when its conform readback left boundaries unverified.
- Source conform reads packet picture times only when the earliest packet in presentation order is a keyframe; an open-GOP stream copy-cut (HEVC into MPEG-TS lists 122 packets for 120 decoded pictures) falls back to the decoder's pictures instead of taking its origin from dropped leading pictures.
- The build receipt's render gate fails closed with its own outcome, `sweep_unavailable`, after two consecutive polls with no readable process list (for example a sandbox that refuses `ps`), instead of waiting out the whole timeout; the gate record carries the reason and `build_receipt.py run` exits 127.
- The refusal for a backend change named a flag that does not exist; it now names `--change-backend`, and a blank reason is refused.
- `audio_duck.py`: `apply` no longer truncates a stem longer than its envelope (it pads with unity), `verdict` no longer passes a stem that was never ducked, the floor comes from live frames only (a stem with none yields no regions and a warning), intermediates are float32, and the lead ramp is no longer counted in the clear zone. `study_compose.py`: trims by the container-relative stream start (a source whose video starts after its audio), anchored SFX start at anchor minus the onset's offset into the trimmed range, lead and tail snapped to whole frames, zoom below 1 and a duck that targets its own stem refused, and `verify` with no cuts reports its own status (exit 3) instead of a pass.
- `audio_duck.py` no longer takes the digital silence around a placed stem for its noise floor, which had merged two phrases separated by room noise into one region; `study_compose.py` tags its exports fully bt709 and defaults the true-peak ceiling to -2 dBTP, the delivery gate's limit.
- A single-place map with a `locator` no longer reserves a route beat it does not draw.
- Renderer: an `image` layer's `x`/`y` offset was applied to its window and again to the picture. The window is now fixed and the picture moves once; the cut-out depth component writes the full offset. **Spec compatibility:** a hand-written spec that animated `x`/`y` on an `image` layer now travels half as far as it did and no longer slides its clip edge; the cut-out component specs the kit writes (`cutout_depth`, `type_behind`) are regenerated by the kit and need no change. The semantics are written in `references/motion-vocabulary.md` (section `image`). There is no spec version field yet, so an old spec cannot be told from a new one: re-render and look.

### Changed

- `analyze_footage.py` exposes `picture_table` and `window_report` so the source window and the conform share one decoded-timestamp implementation; `source-window` output is unchanged.
- The first explicit independent build records its backend choice in `editing/backend.json`, only after its stage succeeded, and a production with existing Premiere work counts as Premiere until a backend is recorded, so a production never moves to another backend silently. The adapters' direct `build()` honours the same choice.
- `build_receipt.py run --status` is capped at the backend's manifest status, so a caller cannot raise a receipt above what the capability record supports.
- Holding a project lease for a build passes the same gates as `session.py claim` (shared `claim_gates`), and overlapping builds of one session keep the lease until the last one leaves; the registry lock file is never unlinked and is verified after locking, so no interleaving of three builds can release a lease under a running one.
- A build that died without releasing can no longer make a later build release a lease the operator reclaimed: stale `took` markers are discarded by the next hold and cleared by every claim, and cleanup refuses while a build is registered under the project lease.
- A Kdenlive/MLT render (`--render`) of a production with no recorded backend records nothing, so it does not stop FableCut from editing it later; a direct `kdenlive_mlt.build()` on another editor's production is refused unless it is rendering.
- The real-state guard is marked in child processes even when `FILM_EDITOR_HOME` is set, folds case on macOS, and `SPLICE87_ALLOW_REAL_HOME=1` is ignored under unittest unless `SPLICE87_NATIVE=1` is also set. Arming an AME lease checks the guard before creating anything.
- Kdenlive is recorded as GPL per file (REUSE: GPL-2.0-only, GPL-3.0-only, GPL-3.0-or-later) and MLT as LGPL-2.1-or-later with some GPL modules.
- **Every regenerated kit graphic is affected.** Masked, moving and sweep-out text exits (`motion_lifecycle.py apply_exit`) now end in an opacity tail that reaches zero before the exit's last frame (the tail is max(4 frames, 50 % of the exit) long and finishes max(3 frames, 30 % of the exit) early, then holds at zero), and a retracting rule is faded out the same way. Before this, the last pixels of the eased travel (the T bar, i-dots, the top of an l) stayed on screen for about five frames at quarter to half opacity. Text therefore disappears a few frames earlier than its exit's nominal end, and a graphic's manifest or cue sheet keeps the old timings only if it was rendered before this change.

### Compatibility

- `plan --json` and `backend_plan.plan()` name the status word `status` (per element and for the primary). The old `validation` key is kept as a deprecated alias for one release and then removed; manifests keep `validation` on disk.
- Independent build records: `status` now carries the status vocabulary word (capped by the backend manifest), and the source-conform outcome labels (`failed`, `synthetic-tested`, `render-validated`) live in `outcome`. A failed conform readback records outcome `failed`, status `implemented`.

## 1.24.0 — 2026-12-07

### Added

- Record a hard runtime cap in director intent for the film master, YouTube or Instagram. Delivery independently measures each applicable file and refuses over-limit and unmeasured exports.

### Changed

- Use the existing local visual index for director screenshots. Confirm the original moving source and its exact decoded boundaries before placing it in the revision.

## 1.23.1 — 2026-12-07

### Fixed

- Lease ownership now matches the thread and process birth. A verified ended Codex turn can transfer reserved production and Premiere generations through the normal recovery entrypoint, preserving operation journals and fencing the old thread.

## 1.23.0 — 2026-12-06

### Added

- Exact-export creative reviews can record a timecoded verdict against an active hard director requirement. Final delivery checks the specific instruction and artifact and preserves mechanical source safeguards.

## 1.22.0 — 2026-12-06

### Added

- Independent audio mastering can enforce an opt-in three-second loudness ceiling. It measures the encoded master and can preserve the ceiling by leaving the integrated target short.

### Fixed

- A successful build receipt corroborates the render step. Director compliance reports retain the plan or readback evidence level until the actual exported picture or sound has been checked.

## 1.21.0 — 2026-12-06

### Fixed

- Archive rediscovery prioritizes unexplored original ranges. It checks prior use by range across versions, withholds rejected intervals, and uses current file hashes to keep verified derivatives and rejected replacements out of suggestions.

### Changed

- Fresh installations link `splice87` and `splice`. Existing owned `film-editor` links keep working. New profiles can request the legacy alias with `--legacy`.

### Added

- Edited archive selections can be inspected with exact decoded source-frame timestamps, including the displayed frames immediately before and after the selection. The inspection flags a requested range outside a confirmed shot and records explicitly permitted cross-shot excerpts.

## 1.20.0 — 2026-12-06

### Added (the director's word is kept)

- `scripts/intent.py`: a requirements ledger in `editing/brief.json` (hard rules and preferences, with who said it, when and where, plus supersede and withdraw history; nothing is deleted). Rejected sources and ranges are matched by size and SHA-256, so a renamed copy, a freeze frame or a rendered composition (through Motion Kit manifests or `intent.py lineage`) is caught. A derived asset without lineage is reported unverified, never clean. Also checked: required inclusions, an unconfirmed participant used as a named introduction or hero shot, and requested camera sound. Participants are kept privately in `.film-editor/participants.json`.
- `native_build.py` refuses a plan that violates a hard requirement before any connector call; `independent_build.py check|build` refuses it by name; `delivery.py check` blocks a definitive delivery with a hard violation and asks for a `director_intent` block when the brief holds hard requirements.
- Compliance levels (planned, implemented, readback-verified, render-verified, creatively reviewed, director-approved) in the creative review; the reviewer now receives the director's requirements.
- `scripts/archive_coverage.py`: how much of the original library has been looked at, what is a candidate, used (recorded per version in the catalogue's usage table, matched by path or by size + SHA-256), rejected by the director, derived with lineage, and which seconds of each video nobody has looked at. `rediscover --want "..."` answers "find something better" from unused selects, matching notes and the longest unexplored stretches, never from rejected ranges. The stage-8 workflow runs it as six steps.
- `archive_coverage.py sound`: every placed clip's camera-sound decision against what transcripts and sound-event analysis found in the used range. Meaningful sound (speech, laughter, voices, the place) that is silent without a recorded reason fails; never-analysed ranges are reported unknown.
- Clips record what happened to their camera sound (`source_audio`: included, ducked, suppressed, replaced or removed, the last three with a reason) and who is in them (`people`).


### Added (a final audio master on the independent route)

- `scripts/audio_master.py measure|master`: measures a rendered file (integrated, short-term maximum, LRA, true peak, sample peak and clipped samples, channel layout, A/V durations and offset) and masters it with one static gain toward a destination preset (the delivery-qa.md targets) or `--target`/`--tp`. When the gain would pass the true-peak ceiling it is reduced and the shortfall reported; no limiter unless `--limiter`, which is reported and refused when the loudness range moves by more than `--lra-tol` (1 LU). Video is copied bit-exact (packet MD5 compared), audio encoded once (AAC 48 kHz stereo), and the delivered file measured again: the record (`<out>.master.json`: input/output sha256, before, parameters, ffmpeg commands, after, tool versions) carries measured numbers only. Digital silence, more than two channels, a failed measurement, an existing output and a duration change beyond one AAC frame are refused or rejected. Balance problems found by `audio_qa.py` are reported as advice for the production, never fixed.
- `independent_build.py build --backend kdenlive-mlt --render --master [--destination youtube|reel|square|none] [--target LUFS] [--tp dBTP] [--limiter]`: the master runs after the render check as its own measured step (`master.receipt.json`), keeps the render as `<name>.unmastered.mp4`, delivers `<name>.mp4` and records `render.master_audio` in the result. `--master` with FableCut or `--proxies` is refused. Exit 6 means delivered but outside the accepted loudness range.
- Status: synthetic-tested (`tests/test_audio_master.py`) and one 16 s synthetic production rendered through melt and mastered: −26.6 → −16.6 LUFS, LRA 2.6 → 2.5 LU, true peak −14.3 → −4.2 dBTP, video packets identical. Measured by automated analysis; nobody has listened.

### Fixed

- The Kdenlive/MLT master dropped a clip's camera sound unless `audio` was set, while FableCut kept it: one production played differently on the two backends. `production_model.clip_sound` is now the one rule: camera sound is kept unless a decision says otherwise.
- Premiere native builds pause when known production storage disappears or changes identity. Resume uses the existing journal after the operator verifies the remounted volumes and Premiere’s media state.
- The storage pinning classifies volumes by filesystem identity, not by a `/Volumes` path: the internal disk's alias in `/Volumes` no longer stops a build (it did, with exit 8, even without registered roots). A plain folder in `/Volumes` that is not a mount point is refused as a stray.
- Pinned removable volumes have their UUID re-read before connector requests (at most every 5 s) and always before `save_project`, so a different drive mounted at the same path stops the build.
- A mid-run storage stop is recorded (`.film-editor/storage-pause.json`, a `storage-pause` journal record and progress phase `paused-storage`; under the data home when the production directory itself is not the one pinned at start). `--resume` is refused until `--resume --storage-verified` re-checks volume identity, every original media path and the portable manifest's sizes and hashes. The refusal lists the operator's checks, including Cancel (never Locate) in Premiere's Link Media dialog after a remount.
- A storage refusal before any Premiere request was sent exits 2 with its own message (nothing to reconcile); a mid-run pause stays exit 8. A malformed `storage-roots.json` still fails (exit 1) and now says how to fix it.
- No automatic save after a storage stop, even when the production directory is intact: the last verified save stays the recovery point (`references/storage.md`), which also gains the drive-disconnect recovery workflow.

- Motion Kit records the rendered movie digest and source identities. Intent checks follow its named output and nested lineage. Native and independent builds refuse hard exclusions with unverified derivative lineage.
- Resume compares the originally pinned mount UUIDs, checks only active inputs against the portable manifest, and blocks Premiere saves and exports while a pause is recorded. macOS volume lookups inspect the mount, including when a production root is a folder below it.

## 1.19.1 — 2026-12-05

### Changed (a fresh session finds the whole studio)

- The skill description and session start name the independent route (FableCut for editable projects, Kdenlive/MLT for masters), so a session without Premiere no longer assumes the connector is required. `references/backends.md` gives a when-to-use table for Premiere, FableCut, MLT, the import and Creative Lab overlays.
- SKILL.md routes offline media, renamed or remounted drives and moved productions to `portability.py audit|relink-plan`, and states its match rule: the manifest's size and SHA-256, a single candidate, never a filename alone.
- Distributed examples and docs no longer name the private development sessions or a personal production.

### Fixed (found by a fresh-session production on the independent route)

- `session.py` accepts a production made by `splice.py start` (`editing/brief.json`, or the independent route's `editing/production.json`) as a project root; before, its status and startup checks refused it for lacking a `.prproj` or `CLAUDE.md`.
- `verify_export.py --black-ok 2` now explains that it needs a range (`0-2.6`) instead of raising a traceback.

### Added (creative development)

- Substantial creative productions use distinct treatments, representative style frames and a short animated study before the full cut (`references/creative-lab/creative-studies.md`). The production mode decides who reviews; a director's study approval is recorded on its exact bytes with `story_review.py approve-artifact`, scoped to the study (an opening is not the film).

## 1.19.0 — 2026-12-05

### Added (Creative Lab on the independent route)

- Rendered overlays (`editability: rendered-overlay` with `editable_source`) build on FableCut and on Kdenlive/MLT (own V3 track). They are counted as overlays, never as native. Render-validated: an alpha ProRes 4444 lower third composites only inside its box and its 2–5 s window (mean difference ≈143 inside, ≈1 outside).
- MLT generator: overlapping entries in one lane are now refused. Before, they were silently shifted later; readback caught a 15-frame shift.

- Private, usage-aware session checkpoints through `splice.py checkpoint` and `session.py checkpoint`, with read-only recovery of Git state, task evidence, observed subprocesses and leases.
- Production orchestration continues ready inline work during independent delegated jobs. The existing session ledger records output reservations before launch, observed progress and explicit retry attempts. Studio Experience shows actionable inline work in status and resume.

### Added (editor changes back into the production)

- `independent_build.py import --production P --result R --out REVISED` reads a saved FableCut project back into a canonical revision: clip timing and trims, title text/position/size/colour/timing and SFX timing/gain, on the frame grid. Any other change refuses the whole import by name. A one-way import, not live sync. Exercised on the 220 s fixture with a title edit through FableCut and an MLT master from the originals that differs only in that title's window.
- Proxy exports are `draft-validated` (not `render-validated`), and the result and pointer carry `media` and `master`. The proxy cache name includes every encode setting.
- The MLT route refuses overlapping SFX or V3 overlays at `check`, naming both elements, instead of failing during build.

### Added (FableCut editing proxies)

- `scripts/proxies.py` and `independent_build.py build --backend fablecut --proxies DIR`: the FableCut editor is staged with constant-frame-rate H.264/AAC proxies (at most 1080p, GOP 15, audio kept) of the camera video, kept in `DIR/<source sha256>/` and reused. The canonical production is unchanged; the result record says `"media": "proxy"` and lists each source-to-proxy mapping (digests, rate, frame count, first/last-timestamp check, offset 0). Proxy generation and the draft export are separate measured steps. The Kdenlive/MLT path refuses `--proxies`: a master always renders from the original media. Status: implemented and synthetic-tested (`tests/test_proxies.py`); the measured export numbers are in `references/backends.md`.

- The shared receipt gate distinguishes managed FableCut exports and encoder jobs from idle applications and connectors. Independent builds now use the same default renderer detection.

### Added (orchestration)

- `references/orchestration.md`: "Keep the orchestrator productive and checkpointed" ties the run loop (independent inline work while workers run, bounded waits, stall inspection from actual activity) to one checkpoint record, `splice.py checkpoint`, including the 20/10/5% account-allowance rules (only when the host shows them).

### Added (Project Independence: independent builds; refs #72)

- `scripts/independent_build.py check|build` builds a canonical production on FableCut or Kdenlive/MLT. The backend is never chosen silently. Negotiation covers every element and the whole plan. Unsupported elements are refused by name. Rendered overlays are counted apart from native elements. Staging and rendering each run as measured processes with build_receipt /2 receipts. Renders are checked with ffprobe.
- FableCut adapter: music fades and ducking, SFX and markers. Kdenlive/MLT adapter: music fades and ducking, SFX, cover-fit video, and explicitly skipped markers. Ducking uses a shared envelope (`scripts/backends/audio.py`).
- Evidence: mixed-media 9 s landscape editions render-validated on both backends with real camera sources. The 220 s long-form plan (10 clips from 6 camera sources, music, SFX, marker) staged with matching readback on both.

### Added (acceptance-gap audit of issue #47)

- Orchestration is operational: `orchestrate_plan.py dispatch/next/start/done/fail/status` with host detection (Claude Code, Codex, none), host-native delegation instructions, a sequential fallback when delegation is unavailable and a run view `orchestration/1` for Studio Experience. It delegates routing to `session.py` instead of duplicating it: model and effort come from `session.phase_route` (harness-discovered `--routing`, `unknown` otherwise; no built-in model names), the worker cap is the session phase's `max_workers`, and every worker is recorded only through `session.py task dispatch` / `complete-worker`, so the per-phase cap and output-ownership checks apply. Progress is derived from the session task ledger; the plan file stores no progress. Interface change: `dispatch` now needs `--project` (and takes `--phase`, `--routing`); `start`/`done`/`fail` take the project from the plan file (`--project` is only a consistency check), and the plan file no longer holds a status.
- A Volume key rejected at a clip boundary is recovered automatically in a normal build (guard of one frame plus targeted repair of that clip, journaled as `key-guard-auto`); `--no-auto-guard` restores the stop-and-recipe behaviour.
- The removal loop of a surgical update now honours `--max-ops` and the host gate; a fake that switches the active sequence mid-build (`FAKE_SWITCH_AT`) proves a build halts without writing to the other sequence.
- Exact, scoped creative artifact approvals bind the director's decision to a preview and its dependency hashes. Cleanup protects the approval records and listed assets, and portability manifests include them.

- Surgical removal batches verify and save the complete surviving timeline before pausing. The journal binds surviving and removed clip IDs to the checkpoint. Production checkpoint defaults and caps depend on timeline size and physical memory; the native acceptance sweep is pending.
- Background and under-picture items are checked for presence like any other picture.
- Retention is one engine, `storage_plan.retention_report` (read by `splice.py status`, `retention.py` and any native sequence step through `retention_kept`); `retention.py` is its command line. It adds `validated.sha256` evidence, current/rollback/in-flight roles, cross-production references, recency and the configured archive root to cleanup's protected set, so film-level `approved`/`final`/`keep` are honoured and only derived files of superseded versions are ever held. One reversible store (`.film-editor/retention-hold`), hold and purge by plan id, lease guard through `session.lease_state`, case/NFC-folded path comparison, symlink refusal on the archive and hold paths, cross-device and hash checks, and master re-hash before any deletion.
- `--resume --repair` restores the automatic key guard from the journal (`key-guard-auto`), so a guarded audio clip is no longer removed and re-placed.
- `story_review.py qa` uses Creative Lab's `motion_lifecycle.reading_time`; `--min-dwell-wps` is an explicit override only.
- `references/native-acceptance-plan.md`: one consolidated native acceptance run for a disposable production.

### Added (production findings as checks and recoveries)

- `--key-guard-frames` and a journaled stop with a resumable recipe for Volume keys rejected at clip boundaries; `--resume --repair` re-places an audio clip whose Volume keys differ from the plan; `source-too-short` preflight for moving sources shorter than their slot; panel entrance and exit mismatch in story QA; `cue_audit` in build reports and `media_presence.py cues`.

### Added (Project Independence, first integration; refs #72)

- Application-independent production model: `references/production.schema.json` and `scripts/production_model.py` (`validate`, `describe`, `wrap`) accept the benchmark edit list as it is, with an optional `version`, and record per element `editability` (native, native-parametric, rendered-overlay, baked), `editable_source` and provenance.
- Backend capability manifests in `references/backends/` for premiere-native, fablecut, kdenlive-mlt, web-render, kit-swift, ffmpeg-composite and resolve-import, with per-capability validation status (researched to production-proven) filled only from evidence. Resolve is a manual import target only.
- `scripts/backend_plan.py`: `discover` (runs no program), `plan` (capability negotiation; refuses with reasons; never changes the recorded backend) and `select` (the only writer of `editing/backend.json`; a change needs `--change-backend "reason"`). Review fixes: plain `discover`, `plan`, `select` and `splice.py doctor` execute no program (versions only with `discover --versions` or `doctor --deep`, cached per resolved path, never a `/usr/bin` shim; `doctor` without `--deep` reports an app's running state as unknown); manifests carry a validated `role` (editor, engine, compositor, import) and only an editor can be the primary or recorded backend; evidence downgraded to the rule "synthetic round trip is at most synthetic-tested" (FableCut editor open, UI save, marker, polyline and counter; kit-swift title.plate; Kdenlive polyline, ellipse and map; Premiere duck and SFX); `select` holds an `flock` on `editing/.backend.lock` across read-check-write with an fsync'd same-folder temp file; an element's own `backend` is honoured or refused; an unknown `--assume` id is refused; statuses below synthetic-tested resolve with printed warnings.
- `splice.py doctor` lists the discovered backends in plain words with a recommended strategy (read-only, no program run); `splice.py status` shows the production's selected backend. No behaviour change to the Adobe/Premiere path. Docs: `references/backends.md`.

- Exact rational frame timing, stable scope and element IDs, asset digests, incremental differences and shared project readback in the existing production model. Both historical benchmark edit lists remain valid.
- Backend execution protocol with explicit route and approval evidence. The first Premiere mapping keeps native PLAN execution and supports explicit track IDs. Its frame and track round trip is fake-connector-tested.
- Shared version 2 build receipts include command status, CPU and RSS, host pressure and swap, disk and output measurements, and reported build evidence. The Premiere adapter writes receipts in its build workflow. It reports job-group survivors where process information is available.

### Added (Creative Lab)

- Creative identity across films: `scripts/creative_identity.py` fingerprints a film from `editing/art-direction.json`, `graphics/*/manifest.json` and its joins (ground colour and texture, palette roles, typography, motion and camera push, photo frame / layouts / entrances / exits / push per card, map treatment and marks, title and location treatments, transitions, style id and borrowings, sound palette) and keeps a private catalogue in `FILM_EDITOR_HOME/identity-catalogue.jsonl` (`record`, read-only and idempotent `backfill` of previous productions, `list`). `check` compares facet by facet (CIEDE2000 for colour: a ground within ΔE00 3 with the same texture is a repeat, within 8 close; palettes under a mean ΔE00 5 repeat, under 10 close; categorical facets repeat at 80 % of at least three attributes) and exits 2 when a facet repeats one of the last five films, unless `editing/creative-direction.md` records `Reuse <facet> from <film>: <reason>` (or the whole-look approval). It reports in-film monotony (motion_lifecycle variety, photo treatments, one push on every card; `--strict` fails on it) and `suggest` proposes alternatives distinct from history (palette sets and grounds far enough away, unused photo layouts, map treatments, title treatments, styles). `creative_direction.py check` runs it when a catalogue exists and `record` adds the film to it; `creative_styles.py suggest` ranks styles recent films used lower. Pixel facets for looks made in any tool (`scripts/identity_pixels.py`): at most 60 frames per film from the newest export per orientation and rendered graphics under `graphics/`, 64 px wide and cached per file, give dominant grounds and grain, a Lab k-means palette and the repeated photo-card-on-ground habit, compared across films and reported as in-film repetition; `backfill` catalogues films that have only their exports. In-film checks run even with an empty catalogue. Studio registry `lab-creative-identity`; `tests/test_creative_identity.py`. Review fixes: an approved (facet, film) pair no longer hides an unapproved repeat of another film (habit check included); unreadable or dangling media files are skipped per file, ffprobe/ffmpeg calls time out and the gate reports the problem instead of a traceback, and `record` writes the identity catalogue before the style history; catalogue writes take an `fcntl.flock` on a sibling lock file and a unique `mkstemp` file; films match on `production_id` (art direction) when present, else name or path; `WALK_CAP` ends the whole walk; `Reuse ...` / `Same look as ...` overrides must start a line (list bullets allowed), negated prose is ignored and film names may contain colons.

### Added (test isolation, native opt-in, Studio Experience lease awareness)

- Tests are isolated by default: under unittest the data home is a throwaway directory unless one is set explicitly, and `tests/test_zz_real_state_untouched.py` fails a run that changed real leases or indexes.
- `tests/native/native_guard.py`: native tests require `SPLICE87_NATIVE=1`, a `.film-editor/DISPOSABLE` project and shown exclusive ownership (both leases held, no other session, port not owned by another).
- `splice.py status`, `resume` and `doctor` report recoverable (stale or zombie) leases, live holders as blockers pointing at `session.py recover`, and point at `native_build.py --resume` when a vanished holder left native operations unconfirmed.

### Fixed (zombie owners and stale-lease recovery)

- A lease whose holder is an exited zombie process (or a reused pid) is stale, not held. Only process identity (state, parent, start time) decides ownership; the heartbeat never does. Zombies are no longer counted as other open sessions (on Linux a `Zl` state is a live multi-threaded process).
- Taking over a stale lease has one gate, inside the claim: `claim`, `startup` and `recover --claim` refuse it (`HELD BACK`) when the vanished holder left native operations unconfirmed, unless `--acknowledge-inflight` is passed (new flag on `claim`, `startup` and `recover`). For the Premiere lease the journals read are those of the project recorded in the lease. This also closes most of the window in which an orphaned `native_build` could keep sending mutations after its holder died.
- `session.py recover [--claim] [--acknowledge-inflight]` diagnoses a blocked claim and recovers a stale lease without signalling any process; `check` stamps a lease heartbeat (and skips the stamp when the lock is busy instead of failing); takeovers log the reason, heartbeat age and unconfirmed native operations.

### Added (native portability and fallbacks)

- `scripts/portability.py`: portability audit of a production's Premiere references, a hashed portable manifest, unique-match relink planning (ambiguous and absent files are listed, never guessed) and a capability matrix naming which stages run without which tools, with each fallback.
- Relink never substitutes a different file: a candidate must match the manifest's size (prefix matches too) and, when the manifest has a sha256, its hash (streamed in chunks); a mismatch is unresolved and listed under `rejected`. Matches carry `verified` (`sha256` or an explicit unverified-by-hash note) and the plan reports `unverified_by_hash`.


## 1.18.0 — 2026-12-05

### Changed (behaviour to know)

- Definitive delivery needs a `factual_integrity` block or a documented `not_applicable` (reason, approved_by, at).
- Photo cards and stacks leave by their own exits; `"exit": "legacy"` restores the old fade.

### Added (Studio Experience)

- `splice.py status` shows superseded editions beyond the latest validated version and one rollback per format (the existing `storage_plan.py retention` dry run). Automatic native sequence retention at validated checkpoints is tracked in #67.

- `scripts/splice.py`, one router for start, resume, status, import, inspire, edit, review, export, archive, doctor, update and help. `help` prints only the syntax the detected host has (`/splice` and `/splice87` in Claude Code, `$splice` and `$splice87` in Codex, plain language otherwise, "unknown host: use plain language" when unsure). import, edit, review, export and archive print the plain-language request and the existing scripts to use; they are not automated.
- First run and `doctor`: first use is detected by a marker in the data home. `doctor [--json]` reports the install version and currency, Python, ffmpeg, Swift and Node, the Adobe apps (installed, running, and whether another session holds a lease, read-only), the web backend, storage roots and free space, and a proposed production root taken from the drives actually mounted. It says what each missing piece means for the director and always exits 0.
- Guided onboarding: `splice.py start | answer KEY VALUE | skip KEY | brief show` runs a stateful, resumable interview stored in `editing/brief.json` (schema 1, the source of truth) and regenerates `editing/brief.md` in the brief template's shape. It discovers the material first and asks only for the rest. A skip is recorded as a default, never as the director's words. "Propose it" gives a reasoned style menu (`creative_styles.py suggest`). `protagonists` and `experiences` follow `brief_check.py`'s format.
- Modes: autopilot, director and expert set approval points and question depth. The safety, factual-integrity, privacy and QA gates are identical in every mode (`SAFETY_GATES`, written into every brief and tested).
- `status` and `resume`: a short dashboard (lifecycle state, stage, phases with their evidence or task-ledger record, review exports, open decisions, storage, blockers such as a lease held elsewhere or an unreadable brief, and one next action). Phases count as done only on real checks (`creative_direction.py check` READY, `delivery.py check` ok, files filled beyond their templates, a review export), never by inference from a later phase. `resume` lists what it will not repeat and the gaps to confirm.
- Safety: the skill checkout is refused as a production; brief updates are locked and revision-checked; an unreadable brief is never overwritten; a skip never replaces the director's own answer without `--force`; only skills linked to this checkout are advertised, and `install.sh` never links the Claude alias to a foreign `splice` skill.
- Alias skill `compat/splice` (`/splice`, `$splice`), linked by `install.sh` (`--no-alias` to skip) and reported by `install.sh status`. Also `references/studio-experience.md`, `tests/test_studio_experience.py` and a CI step.

### Added (Creative Lab)

- Transitions are rendered, not only selected: `scripts/transition_render.py render JOIN.json --out DIR` re-runs transition_select's conditions (measuring motion, brightness and colour from the sources when the join does not state them) and refuses with exit 2 and the missing conditions instead of forcing an effect; otherwise it renders only the transition span as a ProRes 422 HQ clip with a preview frame and `transition.json` (frames, cut frame, conditions, native route, placement). Methods: whip (shifted-copy motion blur along the measured pan, peaking on the cut, scale ramp to 1.1), zoom-through, directional wipe (direction from the join: coordinates, dates or stated), dissolve and dip with motivated lengths, photo-to-video registered on the subject, freeze intro. Every render writes `transition.cues.json` in sound_plan's schema (whip: whoosh leading the cut and peaking on it; zoom-through: air swell; dip: a beat of silence; dissolve and photo-video: notes, no designed cue), and `transition_select.py plan --cues OUT.json` collects a film's transition cues into one plan. Independent ffmpeg rendering, not native Premiere transitions. Recipes `edit.whip` (now working), `edit.zoom-through`, `edit.directional-wipe`, `edit.dissolve`, `edit.dip`, updated `intro.freeze-frame` and `photo.video-match`; Studio registry `lab-transition-render`; `tests/test_transition_render.py`.
- Moving footage inside photographic compositions: any photo slot of `photo_card` and `photo_stack` (editorial, split, scrapbook, polaroid-row, and the stack layouts) takes `{"video": clip, "in": s, "focus": [x, y, w, h]}`. The clip plays inside the frame with the same border, tape, tilt, entrance and exit as a still, cover-fitted with its focus box kept whole; it starts as its card arrives, steps in real time with the render frame and holds its last frame (warned) if it is shorter than its slot. The renderer's photo layer takes a frame sequence (`frames`, `frameStart`, `frameCount`) decoded with ffmpeg into the graphic's assets, so the output stays one ProRes 4444 with alpha. Sound is muted; `"audio": true` emits a native_build audio item with role `location` (the clip's own sound, separate and editable). The manifest records each slot's source, in/out and where it plays (`footage`). Recipe `photo.footage-in-frame`.
- Kinetic words timed to speech: `motion_kit.py render kinetic_words` with `{"words": [{w, t0, t1}], "emphasis": [...], "max_on_screen": 4}` or `{"transcript": file, "from": s, "to": s}` (whisper.cpp full JSON as transcribe.py caches it, timed by its approximate token offsets, or a words list; segment-only timing is refused). Each word appears on its onset frame, phrases break on pauses, clause ends, the line or `max_on_screen`, and clear by the lifecycle before the next phrase; emphasis words are larger, bolder and in the subject colour; vertical and horizontal compositions differ in size, line length and position. The lifecycle audit reads a phrase (`readGroup`) as one reading unit; speech faster than the reading rule is reported (`kinetic.short_holds`, warnings), never hidden. Recipe `type.kinetic-words` is now working; `tests/test_footage_compositions.py`.
- Photographs are no longer a slideshow: `photo_stack` gains four compositions, `editorial` (an asymmetric hero and two borderless supporting crops on a flat ground), `split` (then and now), `scrapbook` (taped prints at slight angles and a handwritten note) and `polaroid-row` (polaroids with typed caption cards); every crop keeps an image's `focus` box whole (`fit_focus`) and scrapbook cards are moved off each other's subjects. Photo cards and stacks leave by entrance-matched exits chosen by tone (drop → lift-away or fall, slide → slide-back or slide-through, develop → fade-to-paper, tape → peel, fan → swing), in choreographed order with a focused card last, gone by the last frame and recorded in the manifest (`lifecycle`, `treatment`). `motion_lifecycle.py variety --photos` reports consecutive or dominant photo treatments; four recipes are registered (`photo.editorial`, `photo.then-now`, `photo.scrapbook`, `photo.polaroid-row`); `tests/test_photo_compositions.py`.
- Subject-aware photographs, independent of Adobe: `scripts/subject_mask.py` + `scripts/subject_mask.swift` (Apple Vision foreground instance matte, person segmentation fallback, registered RGBA cut-out, coverage/box/faces/edge-ratio report, refusal of no or implausible subjects, content-hash cache) and the motion kit's `type_behind` (title between a photograph and its cut-out, face-avoiding placement, at least 35 % readable or refused) and `cutout_depth` (2.5D parallax pinned at the face). Recipes `photo.cutout-depth` (now working through this route) and `type.behind-subject`; Studio registry `lab-subject-mask`; `tests/test_subject_mask.py`.
- Map treatments (`scripts/map_treatments.py`): minimal-editorial, analogue-atlas, topographic, documentary, vintage-postcard and contemporary-infographic, chosen separately from the identity family (`map.treatment` in the style, `"treatment"` per graphic, or `auto`); `motion_kit.py treatments` lists them and explains a motivated default from family, film type, tone and purpose. One treatment per film with per-graphic variants, vertical composed on its own, geography unchanged under every treatment, Natural Earth attribution in the manifest; topographic is stepped hillshade derived with ffmpeg, declared as not elevation. No urban treatment (no city-scale data in Natural Earth). Tests: `tests/test_map_treatments.py`.
- Optional procedural web backend (`scripts/web_render.py` + `scripts/web/render.mjs`): HTML pages that draw any time t (`window.READY`, `render(t)`, `DUR`, `EV`, `TEXTS(t)`) rendered in the locally installed Google Chrome through `playwright-core` (pinned, `npm ci --prefix scripts/web`; never downloads a browser) into ProRes 4444 with alpha or ProRes 422 HQ, with a manifest, the page's events as a timeline and a `native_build` package shaped like the motion kit's. `check` exits 3 with the install hint when Node, playwright-core or a browser is missing; nothing else depends on it. `readcheck` applies `motion_lifecycle.reading_time` to `TEXTS(t)` and reports text outside the frame or the title-safe area. Renders pass the storage gate and claim space in the resource ledger. Two original demonstrations: Swiss-grid kinetic typography (`assets/web/kinetic-swiss`) and a transparent CRT / scanline overlay for footage (`assets/web/crt-overlay`). Studio registry `lab-web-render`; recipes `web.procedural-render`, `type.swiss-kinetic`, `overlay.crt-scanlines`; `references/creative-lab/web-backend.md`; `tests/test_web_render.py` (browser tests skip without the backend).
- Shared audiovisual timeline (`scripts/av_timeline.py`, `references/creative-lab/timeline.md`): one event list (visual-hit, beat, graphic-in/out, cut, transition, dialogue, silence, sfx, music-cue) converted from web pages, motion kit cue sheets, `transition_select` plans (which now carry each join's `t`), music analysis beats, sound plans and dialogue regions. `merge` sorts, dedupes and keeps provenance; `to-cues` proposes an anchored `sound_plan` plan with motivated defaults (palette-dependent graphic in-sounds, impacts in sync, accented beats, whoosh only for whip-like joins; dialogue blocks designed cues unless protected); `verify` measures onsets in the rendered audio and reports planned-vs-actual errors. Recipe `sound.av-timeline`; `tests/test_av_timeline.py`.

### Added (Creative Lab, style library)

- Style library (`scripts/creative_styles.py`, `references/creative-lab/styles/`). It offers a reasoned style menu per film, composes a style into the film's art direction with facets borrowed from other styles, enforces readable ink and accent contrast, and records provenance. `frames` renders four style frames, in either orientation, before a production commits. Seeds: Swiss motion (working), risograph and archive light table (experimental: no halftone or loupe rendering yet). The three seeds are adapted from Lemo-Opuscar's last all-MIT version (`8814b84`); notices are in `LICENSES/THIRD-PARTY.md` and the reuse rules in `references/creative-lab/upstream-lemo-opuscar.md`. Eleven more styles join it: spy titles, silkscreen poster, constructivist montage, ASCII CRT, pixel RPG, paper pop-up, art deco and newsreel, adapted from the same MIT version (experimental, as their signature rendering is not built yet), plus three originals: map explainer and vintage collage (working) and double exposure (experimental).

### Fixed (Creative Lab)

- Map badges are readable: 64 px discs with 40 px display digits at 4.5:1 contrast or better, drawn above the route line (a dash used to cut through the number).
- `story_review.py qa` applies `motion_lifecycle.reading_time` to the readable hold (on screen minus entrance and exit), so plan QA and the kit share one reading-time rule; `--min-dwell-wps` remains as an override.
- Second research record (`references/research/creative-lab-2026-12-pass2.md`): Johnny Harris's own map workflow read from transcripts; sound-envelope, visual-lead and build-order techniques from accessible generic sources; what remains unverifiable stated plainly.

## 1.17.0 — 2026-12-05

### Added (increment 05, storage and retention)

- `scripts/retention.py`: latest validated version plus rollback, reversible hold of superseded files, purge only against a verified independent copy, optional automatic hold on validation, protection of shared, referenced, recent, symlinked and git-tree files, lease and volume guards, and a gate. `scripts/cache_watch.py`: read-only free-space and Adobe cache monitor with a pause gate. `production_roots.py default` never falls back to an internal root while an external root is unusable (opt-in `allow_fallback`).

### Added (factual integrity as a production gate)

- `fact_check.py` classes every finding (contradiction, unresolved, illustrative, exception). `native_build.py` checks claims against `facts-inventory.json` (or `--facts`) before assembly: a contradiction stops the build before any native call, unresolved evidence is journaled. `delivery.py` definitive delivery needs `factual_integrity` (plan and inventory, checked at the definitive stage where unresolved evidence also fails) or a documented `not_applicable`; per-item `fact_exceptions` waive one finding and are listed as exceptions, never passes.

### Added (increment 04, contextual media and factual integrity)

- `scripts/fact_check.py`: plan claims (dates, places, people, counts) and media context checked against capture time, GPS and confirmed people; undisclosed stock or generated material; chronology. Unknown stays unknown: no evidence is a warning, never a pass or a guess.

### Added (media presence, command status, creative approval and brief compliance)

- `scripts/media_presence.py`: source preflight (progressive, CMYK, lossless and truncated JPEGs, empty or undecodable files, judged by their bytes, with the fix), timeline presence (every planned picture is a picture clip of its own media covering its span, enabled and online; audio kept without its picture is reported as such) and sampled exported frames. `native_build.py` runs the preflight before any import and the presence check at every checkpoint and the final readback; a placement that returns only linked audio stops as "the picture is missing". Regression tests cover linked media, overwrites, offline media and targeted repairs.
- `scripts/run_status.py`: `run` keeps the full output in a log, shows a bounded tail and exits with the command's own status; `lint` names pipelines that hide a failure. Source images in tests are now real pictures.
- Creative approval gate: `delivery.py check` (and so lifecycle approval) needs a creative review record bound to the exact master, or a documented exception; `"stage": "review"` keeps it optional for intermediate exports. The review plan hash is checked when the package names the plan.
- `scripts/brief_check.py`: compares a plan with its own creative brief and source evidence (chapters, confirmed protagonists, included and excluded experiences, media types, footage versus stills, variation, geography, authentic sound, requested features) with no universal quotas. `references/studio-evolution-interfaces.md` records what Studio Evolution and Creative Lab each own.

### Added (increment 03, story, picture and review evidence)

- `scripts/story_review.py`: plan QA for cropped story details, titles that cover a detail or leave the phone safe area, small type, missing entrance or exit, reading time, dangling graphics, flash shots, static holds, monotone pacing and missing or misordered story beats; creative reviews as dated records bound to the export's sha256 (story, framing, pacing, title lifecycle and sound, evidenced passes, independent reviewer), evidence carry-over for unchanged spans, and bounded reusable listening extracts. `delivery.py check` validates a `creative_review.record` against the final master.

### Added (native build integrity and host memory)

- Host memory gate for native builds (`scripts/host_memory.py`, issue #47 P0). Between items and before every import batch, `native_build.py` reads system memory pressure, swap use and growth, and the Premiere process's resident size (read-only), and pauses with exit 8 when the host is unsafe. Bounded runs (`--max-ops`), verified periodic checkpoints (`--checkpoint-every`, saved only under `--save`), a resume that refuses a timeline older than the last checkpoint, and a recycle-preconditions verifier that never touches an application.

- Native operation efficiency (issue #47): placements are verified from single-clip reads against a local timeline model, with a bounded full-timeline drift check (`--checkpoint-every`, default 50 operations); the routine active-sequence check reads the project record (`get_project_info`), with the sequence ID compared at activation and every checkpoint; clip-ID-targeted mutations re-check at most every `--active-every` (5). `--full-reads` keeps the old per-placement full read. Build reports carry `native_cost` (calls, clip records, response bytes, connector seconds).
- Production builds always save and verify at checkpoints (at least every 200 operations, plus after imports and at the final readback), whether or not `--save` is given; the saved project file, the open project identity and the journal on disk are checked. `--disposable` (with a `.film-editor/DISPOSABLE` marker) is the only way to skip them.
- `--resume --repair` re-places only journaled items whose clip is missing or wrong, refuses slots holding clips the build did not place, and saves first in production.
- Rate-limited progress (`--progress-every`) on stderr and in `builds/<name>.progress.json`.

### Fixed

- Native builds verify clip identity and timeline and source ranges at connector precision. One-frame overlaps get separate lanes. Resumes use connector receipts to reconcile linked clips, and surgical updates stop before overwrites that could damage retained clips. Fade and envelope keys share one bounded Level curve and are read back before delivery.

### Added (Creative Lab, first wave)
- **Title lifecycle** (`scripts/motion_lifecycle.py`): kit titles, lower thirds, chapter and location cards now arrive, hold and leave by a lifecycle chosen from the film's tone (mirror, pass-through, soft or hard exits; still, breathe or widen holds), choreographed layer by layer and varied by graphic index. Includes a spec audit (reading time, no exit, overrun) and a film-level variety check. `"exit": "legacy"` keeps the old uniform fade. The renderer gains staggered text exit properties (`exitX`, `exitY`, `exitOpacity`, `exitStagger`, `exitBy`, `exitOrder`).
- **Transition selection** (`scripts/transition_select.py`): each join is chosen from evidence about the two shots (intent, tone, pace, measured camera motion, subject position, brightness, colour, sound, verified places). A cut wins unless something is clearly better, showy joins stay rare, and every choice carries its native route and its sound behaviour.
- **Anchored sound plans** (`scripts/sound_plan.py`): every designed cue needs a picture event, a purpose and an exact anchor or it is dropped with a reason. Checks cover density, sync, dialogue protection and licences. Location audio stays separate from designed sound, and invented voices or reactions are refused.
- **Creative recipe index** (`references/creative-lab/recipes.json`, `scripts/creative_recipes.py`): 25 recipes with purpose, needs, source conditions, routes, limits, licensing, validation and status, discoverable a few lines at a time.
- Studio capabilities `lab-title-lifecycle`, `lab-transition-select` and `lab-sound-plan`. Research record with access limits and licence decisions (`references/research/creative-lab-2026-12.md`).

### Changed (Creative Lab)
- Kit exits are no longer a uniform 0.55 s fade; existing specs re-rendered with this kit move differently at the end. Use `"exit": "legacy"` to reproduce the old output.

### Fixed (Studio Evolution increment 01, audio measurement integrity)
- Export QA fails when FFmpeg cannot complete the required loudness and true-peak measurements. Native finishing stops before gain correction or publication when it lacks a usable measurement. A successful measurement of digital silence is reported separately.

### Added (Studio Evolution increment 04, contextual media and factual integrity)
- The media catalogue reports enumeration and retrieval apart from local sample decode and content inspection. Context search can use recorded signage or timestamped acoustic classifier candidates. Song and title checks also detect out-of-bounds chapters and undocumented repeats of a source range.

### Fixed (Studio Evolution increment 04, contextual media and factual integrity)
- Photos retrieval can publish originals on volumes without hard links. Managed copies preserve per-original provenance, and an interrupted exclusive copy leaves an existing destination intact.

### Added (Studio Evolution increment 05, storage and retention)
- Export QA can register verified editions for a reversible retention plan that keeps the latest and a rollback per format and protects approved, shared and unknown assets. Native finish records its export rounds as they arrive. FFmpeg previews use owned, budgeted scratch and a device-specific I/O reservation.

### Added (Studio Evolution increment 06, phase and worker orchestration)
- Session tasks can track phase completion evidence and worker runs by their harness identities. Phase records preserve requested and observed routing, budgets, concurrency and application ownership across a handoff.

### Fixed (Studio Evolution increment 07, native portability and independent fallback)
- Premiere hand-off probes the actual interchange movie against its recorded metadata. Offline relink preserves URL encoding when restored folders contain reserved characters, and the synthetic recovery flow verifies analysis, XML references and an FFmpeg preview. Adobe readiness reports a denied Automation probe before recipe dispatch.


## 1.16.1 — 2026-12-03

### Changed

- Native verification is now attested: `adobe_common.run_script` signs what it dispatched (application, script hash, lease generation) in `transport.json`; `native-verified` needs that signature (`native_status`), otherwise `native-inspected`, and the After Effects renderer refuses an unsigned package. The signature is sealed over the produced files while the lease is held, so a hand-written report or a swapped output cannot establish a verified capability. `docs/adobe-capabilities.md` lists what each experimental capability still needs.
- Subject isolation verification rejects a select-all and an opaque export: the PNG's alpha is sampled (at least 0.2 % transparent and 0.2 % visible).
- The graphics renderer (`motion_kit`) claims its estimated space in the reservation ledger while it renders, so a concurrent render sees it as taken. `docs/storage.md` records which tools are enforced by code and which are only conventions.

### Fixed

- `tools/release.py publish` works from a git worktree (the notes file is written outside the checkout; it failed creating the 1.16.0 GitHub release).
- `scratch.py report` and `session.py status` found no harness scratch folders: the glob narrowed during review no longer matched the real layout (`claude-<uid>/<project>/<session>/scratchpad`). A test now checks a real path. `SKILL.md` routing names `scratch.py` job folders and `resource_ledger.py` reservations.

## 1.16.0 — 2026-12-03

First published release since 1.14.0; it also carries 1.15.0 (application lifecycle, fake application boundary,
publication identity guard), which was never tagged. Notes: `docs/releases/1.16.0.md`.

### Added
- Resource management. `scripts/scratch.py`: budgeted job scratch folders (`with job_dir("sim", budget_gib=2)`,
  or `scratch.py run -- CMD`) that pass the storage gate (new job `scratch`) before creating, refuse writes past the
  budget, are removed on exit (also on errors) and report their peak size; `scratch.py report` lists the largest
  job folders and harness scratch folders (report only), and `session.py status` prints its summary line. Policy
  key `job_scratch_root` (or `SPLICE87_SCRATCH_ROOT`; default `$TMPDIR/splice87-jobs`).
- `audio_qa.py mix` / `audio_qa.measure_mix`: integrated LUFS, LRA and true peak of a mix of several sources with
  per-source gain, offset, trim and limiter, in one streaming ffmpeg pass that writes no stems; `--keep-stems`
  opts in to 16-bit FLAC. A production simulation had left 14 GB of float WAV stems in a scratchpad.
- Orchestration rule: worker intermediates go in a `scratch.py` job folder, deleted before reporting, with the
  peak size in the report.

- `scratch.py run` hardening (review fixes): the whole process group is stopped on a budget overflow, SIGTERM/SIGHUP clean the job folder, signal deaths exit 128+n. Known limits: the budget is polled (about one second of writes can overshoot), sparse and unlinked files are not counted, and a mix measurement of silence or under 0.4 s reports the meter floor (-70 LUFS), not a measurement.
- Migration safety (review fixes): `copy` refuses a migration already rewritten or verified unless `--recopy`; copy and rewrite refuse a destination holding a lease and never clear one; the destination root is re-checked (device and mount) before every file and nothing is recreated if a drive vanishes; sources holding `*.pre-migrate` files are blocked; `verify --quick` records `verified-quick`. The environment override of the Adobe floor was dropped in favour of workload-sized requirements.
- Shared space reservations and a graphics-version retention plan (`scripts/resource_ledger.py`); `scratch.job_dir` reserves its budget there. One system per storage concern: see `docs/storage.md`.
- Storage planning (`scripts/storage_plan.py`, `docs/storage.md`): workload-sized free-space requirement for declared Adobe jobs, per-category storage report, reversible hold and restore for superseded exports, configurable volumes, content-addressed render reuse. Jobs that declare no workload keep the 60 GiB floor.
- `scripts/reference_gate.py`: a conformance gate that re-measures an export's fingerprint against a reference's (cut rate, shot-length distribution, pacing curve, black, cuts on the beat, loudness and quiet moments, on-screen text), or with `--self-check` against the pacing blueprint it was cut to. Each metric has a configurable tolerance, PASS/NEAR/MISS/N/A and a hint; the report keeps measured, to interpret and not available apart and makes no quality claim. Routing in `SKILL.md`, section 4b of `references/creative-reference.md`, a Studio registry entry and `tests/test_reference_gate.py` (synthetic fingerprints and ffmpeg colour-bar clips with known cuts). With `--intent` (JSON or Markdown: what is taken from the reference, what is deliberately different) a declared deviation is DECLARED-DIVERGENCE and an undeclared MISS is flagged for a decision. A derivation guard reports TOO-CLOSE when the export reproduces the reference's cut timing after normalising for length. The report adds the reference's grammar (principles interpreted from the measurements) and review questions the numbers cannot answer. The idea of turning a reference into numbers and gating the render on them comes from the MIT-licensed unclejobs-ai/motion-video-skill; no code was taken.
- Install currency check (`scripts/install_currency.py`): `session.py startup` and `status` report the installed
  version and commit, the latest approved release (GitHub releases, else remote tags; cached 6 h in
  `~/.splice87/release-check.json`; offline is "unknown", never a failure) and a hashed capability inventory
  (Studio registry ids, scripts, technique cards) against the release and `origin/main`. An install older than the
  latest release makes startup `NOT READY` unless `--accept-outdated "REASON"` is given (logged); it never updates
  anything and prints the update command. Tests: `tests/test_install_currency.py`, `tests/test_premiere_client.py`.
- Configurable production storage roots (`scripts/production_roots.py`, `~/.splice87/storage-roots.json`, example in
  `assets/templates/storage-roots.example.json`): roots in priority order with kind, optional volume UUID, free-space
  floor and role; `list`, `resolve` (refuses duplicates such as `/Volumes/X 1`), `default`, `watch` and an explicit,
  self-cleaning `perf` test. Active roots are production roots for lifecycle, cleanup, relocation and preflight;
  without the file the storage policy's `production_roots` are used unchanged. Drive-disconnection protection:
  startup refuses a production on an unavailable root, the storage gate refuses jobs targeting one (not
  overridable), and `storage.py watch` lets long jobs stop between steps. Tests: `tests/test_production_roots.py`.
- Verified production migration (`scripts/production_migrate.py`): `plan` (read-only: size, free space, leases,
  symlinks and every absolute path into the source in projects, build plans, journals, graphics indexes, scripts,
  manifests and `.film-editor` records), `copy` (SHA-256 verified, manifest, resumable, never touches the source),
  `rewrite` (source paths to destination paths in the copy only, `.prproj` through vault.py's offline relink,
  `.pre-migrate` backups, originals never rewritten, lease re-issued at the destination) and `verify` (copy
  re-hashed, every referenced media path under the destination or an allowed external path, nothing pointing into
  the source). Its report states that a Premiere open/edit/render/export test by the root operator is still
  required; removing the source is left to `cleanup.py`'s approval flow. Tests: `tests/test_production_migrate.py`.
### Added (experimental: offline-tested, native runbook pending)
- After Effects compositing recipes (`scripts/adobe_ae_composite.py`, generator 5, through `scripts/adobe_ae.py`):
  `photo_collage` (photographs on a beat grid, contact strip), `registered_pair` (photo and alpha cutout scaling
  apart about a pinned pivot, optional word between), `mask_reveal` (rect, rounded or elliptical, feathered, four
  directions or iris), `track_matte` (footage inside type or a shape), `footage_window` (video in a print's window
  growing to full frame). Media are production-relative, images copied and hashed, video hashed in place; every
  run, verify and render rebinds them. Recipe facts are read back natively; `scripts/adobe_qa.py` measures each.
- `scripts/adobe_handoff.py`: Premiere hand-off check of a decoded AE alpha render (codec, exact frame rate,
  size, Rec. 709 tags) with placement steps; Premiere 26 and AE 27 cannot Dynamic Link.
- Photoshop `scripts/adobe_ps_subject.py` (Select Subject or an external Vision mask into an editable layer mask,
  RGBA cutout at source size) and `scripts/adobe_ps_layout.py` (embedded Smart Objects, clipped Gradient Map and
  Levels, Color Halftone Smart Filter; 1280x720, 1080x1350, 1080x1920).
- `scripts/adobe_demo.py --compositing`: synthetic fixture for the root operator's runbook in
  `docs/adobe-validation.md`. References: `references/adobe-ae-compositing.md`, `references/adobe-photoshop-subject.md`.

### Security
- Studio registry previews run sandboxed (#25): `preview.generate_argv` (argv list) runs only repository scripts
  (`scripts/…`) and known tools (ffmpeg, ffprobe, python3, swift); a legacy `preview.generate` shell string is
  checked against the same list. Commands run in a throwaway directory with a read-only empty `HOME`, a minimal
  environment, time, CPU and size limits, and on macOS under `sandbox-exec` (no network, no writes outside the
  throwaway directory); elsewhere a before/after snapshot fails the preview. Violations are listed under
  "Registry problems". Tests: `tests/test_studio.py` (`StudioPreviewSandbox`).

- Local visual search (`scripts/visual_search.py`, `scripts/visual_index.swift`): index a video or photo library on
  device with Apple Vision (classification labels with confidences, feature prints, optional face count and text)
  over scene-change keyframes, cached and resumable, then `query` free text mapped onto Vision's label vocabulary,
  `similar` by feature-print distance and `explain` the matched labels. No model download, no dependency, no
  network. Label-vocabulary search, not open-vocabulary; run on a public-domain photograph and synthetic clips
  (`docs/evidence/visual-search.json`).
- Visual search library and duplicates: `--library` keeps one incremental index in the data home across
  productions (results name the production), with moved, missing and restored files tracked and never silently
  dropped. Multi-word queries rank by weighted concept coverage, with AND first and an OR fallback. Words with no
  Vision label are reported, so the agent can fall back to contact sheets. `dupes` groups exact (SHA-256) and near
  (feature print under 0.5) duplicates and never deletes. Indexes are written with 0600/0700 permissions, never into
  a Photos library or the Film Vault, and catalogue holds placed after indexing remove frames.

### Fixed

- Studio sample-image captions come from `PROVENANCE.json` (#28).
- Lifecycle: a shared temp folder (such as `/tmp`) is never a production; a stray `.prproj` there no longer breaks
  lifecycle and vault suites (#35).
- Tests: AME QA tests no longer depend on the machine's free disk space; the Studio phone-width probe waits for
  Chrome's page target; the render-match offset-scan test uses a seeded source (it was flaky).
- Adobe free-space gate: scripted After Effects and Photoshop jobs and After Effects renders need free space sized to
  their workload (about 22 GiB) instead of one 60 GiB floor; a job that declares no workload keeps 60 GiB.

## 1.15.0 — 2026-12-02

### Added
- Application lifecycle (`scripts/app_lifecycle.py`, `references/app-lifecycle.md`): discover Adobe apps, launch
  Premiere, wait for the connector by polling, open or create the production's own project from the Home screen,
  verify identity, and quit only what the production owns. `session.py startup` runs it as step 0
  (`--no-lifecycle` to skip). Works with the Premiere Connector's auto-start agent (connector ≥ 1.1.0), so no panel
  has to be opened by hand.
- Regression tests (`tests/test_app_lifecycle.py`): no quit while an unrelated project is open or while open
  documents are unknown; no keystrokes or signals; another harness's lease refuses.

- Publication guard (`tools/identity_guard.py`): commits may carry only the owner's GitHub noreply (and GitHub's own
  addresses); enforced by a pre-push hook, a CI step on pull requests and `tools/release.py check`.

### Changed
- `premiere_client.py call/probe` wait up to 45 s (was 15) for the connector, matching the agent's reconnect loop.
- Unit tests run behind a fake application boundary (`SPLICE87_APP_BOUNDARY=fake`): no test can launch, quit or
  drive a real application. Native tests live in `tests/native/` and run only with `SPLICE87_NATIVE=1`.
- `quit_app` is denied to agents in the canonical list (client-side); only the lifecycle's guarded path calls it.

## 1.14.0 — 2026-12-02

SPLICE 87 Studio: a local, interactive catalogue of what the studio can really make.

### Added
- **SPLICE 87 Studio** (`scripts/studio.py build|open|registry`, `references/studio.md`): a local, static, interactive catalogue in the SPLICE 87 identity (dark first, light toggle). It shows the six visual families side by side with palettes, type and seed variation; all 14 motion components as playable previews rendered from the current code, with their job, parameters, when not to use them and a copyable command; maps with the honesty rules (symbolic and actual routes); the 16 generated SFX categories and the three palettes on one cue sheet; the editorial vocabulary with its Premiere capability status; every technique card, filterable and searchable; a Plan-a-film tool that mirrors `creative_direction.py suggest`; and the roadmap. Renders are cached by component, family, seed, content and source hash, and ProRes intermediates are deleted. Capabilities register as one JSON file each in `assets/studio/registry/`; the Adobe After Effects, Photoshop and Media Encoder integrations and the Illustrator assessment are registered as planned. Recipes: five reusable treatments (then-and-now travel explainer, family archive film, vertical travel reel, concert film, photo-essay). Each has a storyboard made of the rendered previews, its technique cards, sound approach, deliverables and command sequence. `--sample-images DIR` uses public-domain, CC0 or CC BY photographs listed in a folder's `PROVENANCE.json`, credited in the page and only ever read. Tests: `tests/test_studio.py`.
- Registry hardening after independent review: malformed entries are skipped and listed under "Registry problems", preview paths are confined, preview commands run with cwd `$OUT`, a minimal environment and a timeout; an entry for another application marked working without native evidence is shown as experimental. Sandboxing preview commands further is tracked in #25.
- `tools/release.py` (maintainers): a release gate that tags and publishes only a merged PR whose merge commit has green CI and carries the version, changelog section and release notes; each step is confirmed before the next.

## 1.13.0 — 2026-12-02

Media intelligence and final-products archiving. Apple Photos becomes one subsystem (native PhotoKit index, selective iCloud originals, streaming SHA-256 verification, catalogue, triage, transcription), and a finished film is now archived as its final products only.

### Added
- `scripts/photos_verify.py` and `scripts/photos_kit.swift`: verify local originals against Apple Photos with PhotoKit. `status` (reads authorization, never prompts), `index` (private, cached metadata index; staleness visible), `match` (strong name+size, weak size-only candidates; no network), `verify` (streams one original at a time into SHA-256, writes no file; resumable results, a free-space floor re-checked before every file, download and Photos-cache estimate up front, errors kept apart from mismatches, `--dry-run`). Verified files carry the `photos-verified` evidence class: another accessible copy on the same account, not an independent backup.
- `cleanup.py` inventory and plans show how many protected originals are also verified in Apple Photos; `photos_verify.photos_evidence()` exposes that evidence to other tools. Originals stay protected: the evidence never makes them removable.
- `photos_import.py inspect --photos-index`: reports selected assets already in the project by name and size, from the cached index (read-only).
- **Media intelligence** (from a contribution validated in one private long-form production; status per capability in `references/media-intelligence.md`): `scripts/media_catalog.py` (private SQLite catalogue with stable ids, change detection and a run log; `discover --source photos|fs`, `fetch`, `probe`, `posters`, `privacy` holds, `evidence`, `dupes`, `status`, read-only `query`), `triage_sheets.py` and `contact_sheet.swift` (labelled CoreGraphics poster sheets, stable codes), `triage_merge.py` (triage notes, sensitive holds, fetch priority), `boundaries.py` (recording window, event exclusions, subject roles that never overwrite a recorded decision, monthly coverage), `transcribe.py` (local whisper.cpp with confidence and uncertainty flags), `deep_sheets.py` (adaptive timestamped sheets) and `status_page.py` (local dashboard); `references/media-sources.md`, `references/media-intelligence.md` and a synthetic `assets/templates/production-config.example.json`.
- `photos_kit.swift export`: writes one original (network allowed) to a temporary name, checks its size, makes it read-only and renames it atomically; refuses `.photoslibrary` destinations; the same exit codes as `hash`.
- `media_catalog.py fetch`: up-front estimate, storage gate, a free-space floor re-checked before every file, progress with ETA, resume (managed copies of the right size are adopted), iCloud failures recorded and retried, never marked missing.

- **Final-products archiving** (`scripts/cleanup.py`, `scripts/lifecycle.py`, `references/cleanup.md`, `references/lifecycle.md`): the default closeout profile is `final-products` (final YouTube and Instagram videos, approved thumbnails and covers, approved extras). `archive-products` writes one folder per film (no `data/` wrapper, identical deliverables stored once, provenance, licences and QA in a hidden `.provenance/` sidecar), copy-first and verified, to the Film Vault or a folder you name. `reclaim` frees the local copies once the archive verifies, so a production reaches Archived without manual removal. `record-copy` records a second independent copy of an original; `migration-proposal` reports (read-only) how an existing envelope would map to the new layout.
- Editable-source sidecars (`<output>.splice87.json`) let assets made in other applications (After Effects, Photoshop) declare their version, editable sources and inputs; cleanup treats those sources as editable-project material.

### Changed
- `closeout` defaults to `final-products`. Removing editable project material (project, auto-saves, graphic sources, build plans) needs a second, separate confirmation (`--remove-editable-project`), and the summary says it ends timeline re-editing. `final-cut`, `full` and `playback` keep working.
- Originals are removed only when their preservation is verified (a vault envelope copy or a recorded second independent copy, re-hashed at apply); Apple Photos/iCloud verification alone never counts.
- Lifecycle Local cleanup and Archived accept a verified final-products archive as well as a full envelope.
- One Apple Photos subsystem: `scripts/photos_lib.py` holds the PhotoKit helper, index, matching and export used by `photos_verify.py`, `photos_import.py` and `media_catalog.py`; Photos discovery reads the shared index (osxphotos becomes optional enrichment) and fetch uses `photos_kit export` instead of osxphotos' export. `photos_verify.py` and `photos_import.py` behave as before.
- `scripts/swift_tools.py` compiles and caches Swift helpers in the data folder (`photos_kit`, `contact_sheet`); `scripts/whisper_local.py` is the one whisper.cpp model and binary discovery for `song_manifest.py` and `transcribe.py`.

## 1.12.1 — 2026-12-02

Completes the local move to the SPLICE 87 name.

### Added
- `install.sh migrate-home`: moves the personal data folder `~/.film-editor` to `~/.splice87` and leaves `~/.film-editor` as a link to it, so every path recorded in manifests, journals and project adapters stays valid. Refused while a process has a file open in it, while a Premiere lease is recorded, or when both folders exist; `--dry-run` shows the step.
- `scripts/splice_home.py`: one resolver for the data folder (`FILM_EDITOR_HOME`, then `SPLICE87_HOME`, then `~/.splice87`, falling back to `~/.film-editor` until it is migrated), used by every script.

### Changed
- `install.sh` repairs links that reach the repository through an old path (for example after renaming the checkout folder and leaving a link behind), so links point at the canonical location; `status` shows the data folder.
- Documentation names `~/.splice87/` as the data folder.

### Unchanged on purpose
- `FILM_EDITOR_HOME` (still honoured first), each production's `.film-editor/` metadata folder, archive manifests, JSON kinds and the vault marker.

## 1.12.0 — 2026-12-02

SPLICE 87. Film Editor becomes SPLICE 87 ("Cut from a different frame."), an autonomous multidisciplinary creative studio, with a new visual identity, safe production cleanup as a first-class capability, and a short practical README. Every 1.11 creative capability is unchanged.

### Added
- **Production cleanup** (`scripts/cleanup.py`, `references/cleanup.md`): Inventory → Plan → Approve → Apply → Verify → Recover. `space` (what is taking up space), `approve-version` (remove superseded exports, timelines, failed builds, outdated graphics, audio intermediates, previews and experiments after a version is approved; the project stays active) and `closeout` with three retention profiles: `final-cut` (default), `full` and `playback` (needs a second explicit confirmation; never removes originals). Redundancy needs metadata attribution and no reference from anything retained (sequence graph, every `.prproj` here and in other productions, build plans, delivery package, motion specs); unknown files are kept. Plans are HMAC-bound to their content; apply fails closed on leases, project changes, stale plans, changed files, symlinks out of the project, shared media and vault mismatches; it moves files to the Trash or a same-volume quarantine (never deletes), journals every step, resumes after interruption, and `recover` puts files back. Reusable creative discoveries are copied (text only, private paths removed) to `FILM_EDITOR_HOME/contributions/` before experiments are cleared. Premiere sequence consolidation is a connector step after `cleanup.py checkpoint`, never an offline project edit.
- **Natural lifecycle** in SKILL.md: "I like this version", "this is the final cut", "archive this production", "show me what is taking up space" map to the lifecycle step and a measured cleanup proposal; cleanup is never offered while a cut is still under review.
- **Brand identity** (`docs/branding/`): wordmark, symbol, avatar, banners, social preview, palette and type tokens (`tokens.css`, `tokens.json`), motifs, OFL typefaces (Barlow, IBM Plex Mono), editable live-text sources, and a local showcase (`docs/branding/index.html`).
- `docs/capabilities.md`: the full capability status table and architecture, moved out of the README.

### Changed
- Renamed to SPLICE 87. The README is rewritten for first-time users (install, make, revise, approve, archive and clean up); detailed material lives in `docs/`.
- Skill name and folder slug are `splice87` (preferred invocation `/splice87`); the repository moves to `rikilamadrid/splice87` (GitHub redirects the old URL).
- `install.sh` links `splice87` and keeps `film-editor` working through `compat/film-editor/SKILL.md`, a pointer stub that defers to the root `SKILL.md`. An install made before the rename (a `film-editor` link to this repository) is migrated to the stub; `--no-legacy` skips the legacy links; `uninstall` removes only links that resolve to this repository or its stub.
- `session.py link` now links the skill into a project as `.claude/skills/splice87`.
- CI validates both `splice87` and `splice87/compat/film-editor` with `skills-ref`.

### Fixed
- `vault.py reclaim-apply` re-scans Premiere project references at apply time and refuses a plan when a project changed after planning (#12).
- `vault_catalogue.py` skips only an envelope's own `data/` payload, not every folder named `data` (#13).
- `photos_import.py`: stale staging folders from a killed import are cleaned (marker-checked, never younger than 6 h); an asset whose destination names are taken is reported unresolved without stopping the run; osxphotos duplicate renames get a deterministic UUID-suffixed name (#14).

### Unchanged on purpose
- `FILM_EDITOR_HOME`, `~/.film-editor/`, `<project>/.film-editor/`, JSON `kind` strings, the vault marker `.film-editor-vault.json`, script names and CLI flags keep their names, so existing data and projects need no migration.

## 1.11.0 — 2026-12-02

Creative intelligence by default. Every film now gets the craft of a documentary editor and motion designer without a director's prompt: a short creative direction and a per-film art direction, technique cards chosen by narrative job (and the ones left out), animated maps and routes from real geography, typography and annotation, photograph and document storytelling, music supervision, designed and synchronised sound, J/L-cuts, and re-staged vertical versions. Premiere execution became incremental and resumable. Grounded in a timestamped, evidence-labelled study of documentary explainers (Johnny Harris, Vox Borders), translated into transferable principles, not presets.

### Added
- **Creative workflow by default** (SKILL.md "Creative intelligence", `references/workflow.md` stages 1, 4, 5, 6, 7, 10, 12, 13; `references/creative-review.md` creative criteria judged on the rendered result).
- **Reference study** `references/research/reference-study-documentary-explainers.md`: 19 films (2017–2026) observed through normal playback and measured (shot lengths, audio envelope), with timestamps and observed/measured/inferred labels; no media redistributed; no affiliation.
- **Motion renderer vocabulary** (`scripts/motion_render.swift`, `references/motion-vocabulary.md`, `examples/motion/`): paths with draw/trim/arrowheads and hand-drawn wobble, ellipses that draw on with overshoot, photo cards (border, shadow, caption, rotation, card transforms), procedural paper/grain/vignette textures, blend modes, a 2D camera with parallax depth, handheld and stepped motion, motion blur, orthographic globe, graticules, georeferenced rasters with grading, multiple actual/symbolic routes, area labels, animated highlight and border tracing, glow/blur/shadow effects, pitch with tilt-shift and haze, multi-line and fitted text with plates and typewriter reveal, `--cues` (timed sound events), `--manifest`, `--measure` (CoreText metrics) and `--check/--strict` (title-safe and minimum text size per orientation).
- **Original sound design** `scripts/sfx_synth.py` (16 procedurally generated, licence-free categories: tick, tap, pin, paper slide and land, pen-draw of any length, circle scribble, page turn, shutter, typewriter, soft air, swell, soft impact, room tones) and `scripts/sfx_cues.py` (a renderer cue sheet becomes a sample-accurate SFX stem with palettes, spacing and density limits, humanisation, pan and a `native_build` audio fragment); `references/sfx-vocabulary.md`.
- **FFmpeg plan preview** `scripts/plan_preview.py`: renders an `edit_build` plan (picture tracks, alpha graphics, J/L audio lanes, ducked music, `sfx` lanes) as a labelled sketch when Premiere is unavailable.
- **FFmpeg plan preview** (`scripts/plan_preview.py`, `references/premiere.md` §6c): renders an `edit_build` plan to a labelled H.264/AAC sketch when Premiere is unavailable (framing modes, alpha cards, paper ground, J-cuts, music ducking, optional `sfx` stems, `--range`, `--size`, segmented for long plans, loudness report); never overwrites, never beside sources. Tests: `tests/test_plan_preview.py`.
- **Motion kit** (`scripts/motion_kit.py`, `scripts/geodata.py`, `references/motion-kit.md`): one style file per film (six identity families: night-atlas, sand-relief, archive-desk, field-notebook, clean-editorial, travel-journal; `--seed` varies fonts, hues and texture; refuses to repeat the previous film's style) plus small content JSON become finished graphics. Fourteen components: title, lower third, location (with locator globe), date ticker, route map (base, highlight, markers, route, labels), globe zoom to regional relief, region highlight, annotate (hand-drawn or clean), document (zoom to the sentence, highlighter, pen circle), photo card, photo stack, map window (a movie with an animated transparent hole), chapter, counter. Each writes the renderer spec, a ProRes 4444 movie, cue sheet, manifest, six-frame preview, a `native_build` package and, with `--sfx`, the SFX stem; every render runs the strict title-safe check, vertical layouts are built, not scaled. Places need coordinates from the content or Natural Earth, routes are symbolic unless given, and the manifest records sources and attribution.
- Motion kit, legibility and pacing: overlay text (title, lower third, location, date ticker, annotate labels) gets a soft, heavily blurred ink pool behind it, fading with the text (`scrim: false` turns it off; a test measures at least 4.5:1 text contrast over a bright frame); overlay type is near-white; the location date and coordinate lines are at least 34 px. Photo cards and stacks start arriving on frame 0 and land by about 0.75 s; stack and scatter cards are 28-36 % of the width (55-65 % vertical), overlapping like a pile, and the focus card lifts to about 60 %.
- **`geodata.py`**: SHA-256-pinned Natural Earth download (countries 110m/50m, coastline, lakes, rivers, populated places, 50m relief rasters) into `FILM_EDITOR_HOME/geodata`; `place` resolves coordinates and lists candidates instead of guessing.
- Tests: `tests/test_motion_kit.py` (style determinism and contrast, history refusal, place resolution on fixture geodata, content refusals, every component under `--check --strict` in both orientations, cue sheets, alpha hole, `native_build.load_plan`, no writes outside the output folder).
- **Execution safeguards in `native_build.py`**, from the director's real productions (`references/premiere.md` §6b, `references/workflow.md`):
  - a build journal (`<project>/.film-editor/builds/<sequence>.jsonl`, intent before and done after every mutation step) and `--resume`, which reads Premiere's actual items, sequence and timeline, reconciles them with the journal and the plan, skips what is verifiably present and never repeats an unverifiable, non-idempotent step (Lumetri, Hard Limiter, markers; `--redo-unverified` after the director checked);
  - import reuse by name, media path and size, batched imports (`--import-batch`, default 8) with a per-batch timeout (`--import-timeout`); a timeout reads back what arrived, records it and stops with exit 4 naming the likely modal dialog, with no automatic retry;
  - `--update` for surgical revisions by plan `id`: clone to the next version, `create_checkpoint`, then remove, move and add only the changed items; it refuses APPROVED sequences;
  - lease re-verification (`session.py check --premiere --generation N`) every `--lease-every` mutations (default 10) and before every batch import; a failed check stops with exit 7 and sends nothing further. `native_finish.py` re-checks before every export, correction and save.
- `session.release_before_cleanup`, called by `storage.py archive-dirs`, `vault.py reclaim-apply` and lifecycle archiving: leases are released first, and only then is project metadata removed.
- Tests: `tests/test_build_resume.py` (fake server extended with persistent state, hang or lease-loss injection and `clone_sequence`).
- **Creative technique library**: `references/techniques/` (an index and nine family files of decision cards: story, editing, graphics, maps, photos, motion, music, sound, vertical) and `references/research/reference-study-documentary-explainers.md`. `scripts/technique_search.py` prints only the cards a film needs (`--tags`, `--any`, `--query`, `--ids`, `--list`, `--brief`; exit 1 on no match).
- **Creative-direction gate**: `scripts/creative_direction.py` (`init`, `suggest`, `check`, `record`) and `assets/templates/creative-direction.md`. `check` requires every section answered, chosen and left-out cards with reasons, a "Never:" line for the music, a valid `editing/art-direction.json`, and a look not already used by another film (`style-history.jsonl`, `style_hash()`, with a director-approved escape). The workflow wiring is not part of this change.
- **Creative pulse**: `scripts/creative_pulse.py` (`status`, `plan`, `log`) and `references/creative-pulse.md`: an on-demand, bounded refresh with evidence labels; no automatic scheduling.
- Tests: `tests/test_creative_direction.py`, `tests/test_creative_pulse.py`.
- **`photo_ingest.py`**: photographs as first-class media. Incremental ingest from ZIPs or folders with SHA-256 dedup, byte-for-byte read-only copies and zip-slip-safe member paths; EXIF date, offset, camera and GPS read in pure Python (0,0 is no fix; nothing is inferred); numbered contact sheets (RGB-normalised, unlabelled when ffmpeg has no `drawtext`); `pick` and `report`. New `references/photography.md`.
- **`geo` layer in `motion_render.swift`**: maps from GeoJSON with an animatable equirectangular camera (`cx`, `cy`, `zoom`), antimeridian wrap, highlighted countries, route arcs drawn by projected length, and markers with haloed labels. Documented in `references/motion-design.md`.
- Tests: `tests/test_photo_ingest.py`, `tests/test_motion_render.py` (macOS; skips without swift), and a `cover_fit` case in `tests/test_native_build.py`.

### Changed
- A plain re-run of an interrupted build is refused (exit 2) until `--resume`; a finished build's journal is set aside when its sequence is gone.
- `session.py release` and `handoff` work on a project whose markers or folder were already removed, and never recreate it.
- `premiere_client.Client.call_json` accepts a per-call `_timeout`.

### Fixed
- The renderer's cue sheet (`{"events": [...]}`) produced no sound in `sfx_cues.py`, and ellipse/rect markers emitted no `land` cue (found while producing the demonstration film).
- Text layers drawn after a `geo` layer with labelled markers were missing or offset: `CTLineDraw` moves the text position, which `saveGState` does not restore. The renderer now resets it after the labels and at the start of every text layer.
- `native_build.cover_fit` could return a crop of about -1e-14 on an exact fit, which the connector rejects and which aborted a build; crops are clamped at 0.
- `photo_ingest.py sheets` no longer raises `NameError` on a project with no photos when ffmpeg lacks `drawtext`.

## 1.10.0 — 2026-12-01

A production is delivered only with its publication assets: the delivery package becomes mandatory, verified, and required for Approved.

### Added
- `delivery.py check` requires every package path (master, exports, QA, thumbnails, project, review) to resolve inside the project folder: absolute paths elsewhere, `..` and symlinks that leave it are problems. `native_finish.py` records the export's `sha256` in its QA file, and `delivery.py check` verifies it when present.
- **`scripts/delivery.py check`** verifies the delivery package recorded in `exports/delivery.json`:
  - the final master, and a platform export per platform, each decoding and demuxing completely, with a technical QA record that has no failure;
  - the YouTube thumbnail (at least 1280×720, 16:9, under 2 MB) and the Instagram Reel cover (1080×1920), each with its safe-area sidecar: key text and subject inside the 3:4 profile-grid crop and clear of the Reel UI, and thumbnail text clear of the duration stamp;
  - 2 or 3 options per asset, with the recommended one among them, and editable sources;
  - title, description, and music credits with a rights assessment;
  - the editable `.prproj`;
  - an independent creative review (the reviewer is not the author).

  An asset that does not apply is recorded as not applicable, never omitted. `delivery.py template` prints a package to fill in.
- **`delivery.py candidates`**: frame candidates from the finished film, inside every picture item of its plan, ranked by sharpness (variance of the Laplacian), exposure and contrast, one per shot, soft frames marked, extracted at full size.
- **`delivery.py compose`**: one thumbnail or cover option from an editable spec: crop around a focus, an optional grade, a title hierarchy and backing shapes rendered with `motion_render.swift`, the JPG (re-encoded under 2 MB for YouTube), a safe-area sidecar, and a preview. YouTube previews show 360×202 and 168×94; Reel previews show the grid and UI guides and both grid crops. **`delivery.py sheet`** builds the options' contact sheet.
- `references/publication.md` §7 (the mandatory package and creative standard), with SKILL.md, workflow stage 13 and lifecycle updated.
- `tests/test_delivery.py` and `fe_testkit.make_delivery_package` (synthetic media).

### Changed
- **`lifecycle.py set approved` requires `delivery.py check` to pass**, and records what it verified. Productions approved before 1.10.0 keep their state.

## 1.9.0 — 2026-12-01

Multi-person reframing for platform versions, and a continuity advisory for concert films.

### Added
- **`scripts/reframe.py`**: plans a 16:9 ↔ 9:16 reframing from per-frame subject boxes (Apple Vision face and human rectangles from `scripts/vision_dense.swift`, the helper `frame_track.py --detect` already runs), with anonymous frame-to-frame subject ids and passers-by ignored. Treatments: `hold` (one static crop for everyone, cut on beats when they move), `split` (two stacked crops for two subjects too far apart), `cut` (round robin between subjects on beats), `punch_in` (a tighter crop from a downbeat inside a long single-subject hold, as a cut) and `letterbox`. Output in the native-builder plan format: one picture item per segment with static position, scale and crop, matching the builder's cover-fit, plus an optional continuous audio spine. `reframe.py check` verifies that no tracked subject is out of frame longer than `--max-exclusion` (4 s), that every exclusion starts at a cut, and that nothing pans.
- **`scripts/continuity.py`**: an editorial continuity advisory. It reports stretches without performer or audience, personal reactions that run long or come back to back, how often reactions return to the stage or crowd, full reaction → performer → audience movements, and unlabelled picture time. Labels come from the plan (`content`) or a per-source-range labels file. Advice only (`--strict` exits 2).
- `references/reframing.md`; `tests/test_reframe.py` (synthetic boxes and plans, including a load of the planned items through `native_build.load_plan` and `layout`).

## 1.8.0 — 2026-12-01

Song identification with recorded evidence, a check that every on-screen song title matches the audio under it before export, and a Film Vault found by volume UUID after a rename.

### Added
- **Song manifest** (`scripts/song_manifest.py`, `references/song-manifest.md`): per source clip, song segments in source seconds with status `verified` | `probable` | `unresolved`, a confidence and typed evidence (`lyrics`, `melody`, `recognition`, `setlist`, `visual`, `tempo`, `chronology`). `validate` enforces the rules: verified needs at least two independent evidence types and confidence >= 0.8, unresolved names no song, and segments are sorted and do not overlap.
- **Local lyric matching**: `song_manifest.py transcribe` cuts clip windows with ffmpeg, transcribes them with whisper.cpp's `whisper-cli` (model configurable, default `~/.film-editor/models/ggml-large-v3-turbo.bin`) and fuzzy-matches the transcript to caller-supplied candidate lyrics. The result is one `lyrics` evidence item. No network calls.
- **Cross-sequence title consistency**: `song_manifest.py check --manifest M --plan P ...` maps every song title in native-builder plans (`titles[]`, `graphics[]`, `video[]` items with a `song`) to the audio under it and reports mismatches, titles over unresolved, probable or unmapped audio, and one clip segment titled differently.
- **Musical metadata check before export**: `native_finish.py` runs it before the first export when the project has `.film-editor/song-manifest.json` (or `--song-manifest`) and `--plan` is given. Problems refuse the export unless `--allow-title-mismatch REASON` is given, and the reason goes into the QA file. A manifest without a plan refuses the export too (the titles cannot be checked); only `--allow-title-mismatch REASON` lets it through, recorded in the QA file. The check is made for the exported sequence (`--sequence`): a plan of a sibling sequence cannot satisfy it. `--no-titles` states that the film deliberately shows no song titles (otherwise zero titles is a problem).
- **Vault found by volume UUID, not by name**: when the registered root is missing but its volume UUID is mounted elsewhere (a renamed volume), `vault.py` resolves the new mount point at runtime (`diskutil info -plist UUID`, `findmnt` on Linux) and still checks the UUID and marker. `storage.py preflight` and `session.py startup` state the rename and the command to run, and do not fail obscurely. An unmounted UUID is reported as such.
- **`vault.py relink-mount --from OLD --to NEW [--apply]`**: after a rename, rewrites the vault config, the storage policy, `productions.json`, the vault's manifests and lifecycle records (never envelope `data/`) and the production symlinks. It is a dry run by default, logs every change, backs up local configs, and is idempotent. It refuses unless NEW is the registered volume and OLD is gone, and it refuses links whose new target is missing. Links inside `protected_productions` are skipped and reported (`protected_skipped`), and an empty leftover folder at the old mount path (left behind by a rename) is ignored, never removed. `locate_volume` is cached for a few seconds per process.
- `tests/test_song_manifest.py` (synthetic songs, a fake `whisper-cli`) and export-check cases in `tests/test_native_build.py`.

## 1.7.0 — 2026-12-01

A permanent production lifecycle, and a test suite that passes in one process.

### Added
- **Production lifecycle** (`scripts/lifecycle.py`, `references/lifecycle.md`): Active → Editing → Review → Approved → Local cleanup → Archived, recorded per production in `.film-editor/lifecycle.json` (schema-validated; an invalid file is refused, never reset) with who, when and the evidence of every move. Only listed transitions are allowed. Approved needs the director's name and the deliverable sequences. Local cleanup and Archived need the vault copy verified on the identity-checked Film Vault: the envelope re-hashed against its manifest, a `.prproj` holding each deliverable sequence, every media file those sequences reference (object-graph walk, nested sequences included) resolving on the vault with matching size and SHA-256, and a full local ↔ vault comparison with zero local files lacking an identical vault copy. Archived also needs the local cleanup completed or an explicit exception (`lifecycle.py exception --reason --approved-by --keep`). The Archived record goes beside the vault envelope and into `FILM_EDITOR_HOME/productions.json`; then only the local state file and empty folders are removed. The tool deletes no media (removal stays `vault.py reclaim-plan` / `reclaim-apply`). Productions in `protected_productions` are refused by every command and not read by `status`.
- **Lifecycle gate on archival, relocation and cleanup**: `vault.py archive` of a production and `storage.py relocate-plan` / `relocate-apply` need Approved or later; `vault.py reclaim-plan` / `reclaim-apply` need Local cleanup; protected productions are refused in every state. Paths outside every production are not gated. Closing a project in Premiere never changes the state.
- `lifecycle.py status` across the storage policy's `production_roots` plus the index (productions whose local folder is gone).
- `storage.py preflight` (and so step 4 of `session.py startup`) adds a `lifecycle:` note for every Approved, Local cleanup or Archived-by-exception production still occupying a production root or internal storage, with its size. A note, never a blocker.
- `tests/test_lifecycle.py` on synthetic productions and a synthetic vault volume.

### Fixed
- **Test isolation**: `python3 -m unittest discover -s tests` passes (it had 11 failures and 3 errors). Test modules no longer set `FILM_EDITOR_HOME` or `FILM_EDITOR_STORAGE_POLICY` at import (discovery imports every module first, so the last one won); they declare it with `tests/fe_testkit.py`'s `ModuleEnv`, applied in `setUpModule` and restored after. `tests/test_session.py` parses its options in `main()` (or `setUpModule`) instead of at import, and skips under discovery outside a Claude Code or Codex session. The script-style suites (`test_audio`, `test_production`, `test_session`, `test_skill`, `test_smoke`, `test_youtube`) are also exposed as unittest cases, so discovery runs them instead of finding none.
- `premiere_client.py` and `yt_common.py` read `FILM_EDITOR_HOME` when called, not at import (`yt_common.home()` replaces `HOME`).
- `test_skill.py` guards both: no import-time `FILM_EDITOR_HOME` capture in library scripts, and no import-time environment or argv handling in test modules.

### Changed
- CI also runs the whole suite in one process (`unittest discover`).
- **Relocation to the vault now needs an Approved production** (the director's rule: only completed, verified, approved productions are archived, relocated or cleaned up). Relocating an Active, Editing or Review production's exports or renders, which 1.6.0 allowed, is now refused with the reason; the production is skipped in the plan and again at apply.

## 1.6.0 — 2026-12-01

Permanent storage management: every production starts with a storage preflight, disk-intensive jobs are refused when the internal SSD is low, and bulky material moves to the Film Vault through a verified, logged relocation.

### Added
- **`storage.py preflight`** (mandatory at production start; step 4 of `session.py startup`): internal and external free space from `statvfs` (never `du`), the Film Vault mounted with its registered volume UUID and marker, the production's estimated needs (source media × configurable multipliers), large duplicates across productions and against the vault (size first, then SHA-256; one inode counted once), and the scratch, cache and staging locations against the policy, including the Premiere media cache and the `.prproj` scratch-disk settings (read-only: `set_scratch_disks` stays denied; the report tells the director what to change).
- **Storage policy** `FILM_EDITOR_HOME/storage-policy.json` (or `FILM_EDITOR_STORAGE_POLICY`): tiers healthy ≥ 80 GB, warning < 60, restricted < 40, critical < 25, refused tiers, external minimum, estimate multipliers, production roots, protected productions, vault destinations, relocation folders, expected paths.
- **Storage gate** (`storage.gate`, `storage.py gate --job ... --target ...`): at the restricted and critical tiers, exports (`native_finish.py`), renders (`remaster.py preview|build|mezzanine`), imports (`native_build.py` with packages or stills, `yt_acquire.py import`), downloads (`yt_acquire.py fetch`) and archive extraction (`takeout_import.py import`, `takeout_batch.py import --project`) are refused before they write, with the recovery steps; `--storage-override` on the director's explicit word. Graphics-package generators outside the skill can call `storage.py gate --job package` (none in the skill does yet).
- **Vault-first placement**: with a vault registered, archive extraction and downloads onto the internal volume are refused (stage on the vault).
- **`storage.py relocate-plan` / `relocate-apply`** (`scripts/storage_relocate.py`): policy-selected exports, experiments, graphics packages, renders, proxies and transcodes move to the vault; originals only when the director lists them in `relocate.originals_allowed`. It skips anything a `.prproj` of any production references, open files (`lsof`; unknown means nothing moves), files modified in the last 15 minutes and protected productions, re-checks every plan entry against the policy and the vault at apply, and recovers interrupted runs. Copy via `.partial` with fsync (`F_FULLFSYNC` on macOS; a failed copy removes the partial and stops), SHA-256 on both sides (a mismatch removes the fresh copy and stops), original renamed aside, symlink created and verified (else rolled back), only then unlinked. JSONL log in `FILM_EDITOR_HOME/storage-relocations.jsonl`.
- **Periodic hygiene**: `storage.py inventory` (allocated bytes per production and kind, largest files, relocated links), `storage.py plan --older-than-days N` (unreferenced reproducible intermediates older than N days), `storage.py hygiene` (stale browser code-sign clones and agent scratch folders; report only, `--remove --yes` to remove those not in use).
- Preflight reports **offline references** per main project, apart from backups and auto-saves, as notes (cleaned-on-purpose files are legitimate); relocated files behind an unmounted vault are named.
- **`storage.py archive-dirs`**: stale agent scratch folders archived to the vault with a per-file SHA-256 check; refuses open folders and writes in the last 12 h. Hygiene removals report `statvfs` free space before and after.
- **Takeout bare-media parts**: a part holding one oversize file arrives as a bare media file; `takeout_batch.py` identifies it by its download URL's `i=` index (part = i + 1, from the macOS where-from metadata or `--bare-part FILE=N`), imports it byte for byte as that part (`takeout_import.import_bare`) and no longer reports it missing. **`takeout_batch.py tidy INBOX [--apply]`**: `name (1).zip` copies removed only after a full SHA-256 match, `.crdownload`/`.part` partials only after a byte-prefix match with the completed file, never while open.
- `tests/test_storage_policy.py`: tier thresholds and refusals (pure and through real entry points), `.prproj` reference and scratch-setting parsing, relocation safety (SHA mismatch stops, rollback, open, recent, referenced and protected files skipped, unknown open files refuse), duplicate detection, the vault UUID check, hygiene and the older-than plan, offline-reference reporting, scratch archiving, Takeout bare parts and tidy proofs.

### Changed
- Storage tiers are now absolute and configurable (healthy 80 / warning 60 / restricted 40 / critical 25 GB) instead of 100/75/50/25 scaled by disk size; `housekeeping` is renamed `restricted`. `storage.py status` exits 2 at a refused tier.
- Free space is read with `statvfs`.
- `session.py startup` adds a storage step; editing stays allowed at a restricted tier, disk-intensive jobs do not.
- Tests that run gated scripts use `tests/fixtures/storage-policy-tests.json`, so a low disk on the test machine does not refuse them.

## 1.5.0 — 2026-11-30

The production startup becomes one mandatory command, the native builder gains the techniques validated in a concert production, and the unified orchestration model (one orchestrator, the sole Premiere operator) is written into the skill.

### Added
- **`session.py startup --project ROOT [--expect-project NAME]`**, the mandatory production start of the Premiere operator. Three checks, in order, each stopping the start: the connector answers live and `get_status` reports the panel connected **and names the active project** (the expected one); every denied tool is refused before it reaches the server; the session takes the exclusive Premiere lease (`claim --premiere`) and is verified to hold it alone (for this project, at its generation, no other session on the connector port or open in the project). Exit 0 only with `startup: READY`; it mutates nothing in Premiere. `preflight` now prints the active project. Tests: fake MCP server for the connector steps, the lease step in-process with the harness identity stubbed.
- `native_build.py`: package `photos[]` (a box-sized PNG replaces the plan item at 100 % in its box, with the package's keyframes), `freeze_at` stills (ffmpeg extracts the exact source frame before any Premiere call, so a missing source or a frame past the end stops the build first; `--media-root`, `--stills-bin`), keyframes on the four crops (plate wipes), keyframe times clamped to the clip, plan `motion[]` re-based after cover-fit, the `xerox` look preset (Lumetri saturation 0, contrast 45, blacks −20), markers normalised (`t` for `time`, unknown types become comments), bins created when an import needs them, layer files looked up next to the spec then under `--project` (a missing one stops before Premiere), and a JSONL audit of every connector call next to the plan.
- `native_build.py` puts a **Hard Limiter safety ceiling on every audio clip** (`--limiter-ceiling`, default −2.5 dB = Maximum Amplitude 0.975 with Limit True Peak on; `--no-limiter`), converted with `premiere_levels.py` and recorded in the build report.
- `premiere_client.Client(log=...)` and `open_client(log=...)`: optional per-call audit; `status_project()` reads the active project's name from `get_status`.
- `tests/fake_premiere_mcp.py` reproduces locked tracks redirecting a linked half to the next unlocked track (overwrite onto a locked track fails), `create_bin`, and a `get_status` with no active project.
- Regression tests (no Premiere): linked video/audio halves removed by clip id wherever they landed, photo orientation (the builder fits with Premiere's own dimensions; `oriented_size` turns a plan's ffprobe `src_size` plus `rotation`/`exif_orientation` into the displayed size, and a disagreement with Premiere is reported as a NOTE), crop calculations (same aspect needs no crop, the crop leaves exactly the box visible, anchors), numeric parameter normalisation (Lumetri and looks by index, Hard Limiter values, track names, markers).
- `references/creative-structures.md` §8 **Concert films: concert first**: long musical passages cut on musical structure, titles 1–2 s, graphics as punctuation, and when not to.
- `references/premiere.md` §3: the native build's role → track mapping (background → picture → panel → photo → graphics by `z_order`; audio spine → secondary → ambience).
- `references/sound-mixing.md` §5: finishing loudness natively (export, ebur128 measurement, one gain-only offset on every track, re-export), and the safety-ceiling limiter's normalised scale.

### Changed
- `native_build.py` replaces the characters Premiere refuses in track names (`\ / : * ? " < > |`), which otherwise open a blocking "Invalid Track Name" dialog that times out every later call.
- `SKILL.md`, `references/orchestration.md`, README, getting started and troubleshooting describe the unified model: one orchestrator runs the operation and is the sole Premiere operator after `startup`; sub-agents never touch Premiere, a `.prproj` or the leases, and never run the connector or the client.
- `native_build.py` stops before Premiere when a package layer file is missing (it used to fail at import).

## 1.4.0 — 2026-11-30

Premiere Connector verification becomes a permanent production-startup requirement, and the creative-structure, layout and typography techniques from two productions are released.

### Added
- **Connector preflight** (`session.py preflight --project ROOT`), mandatory before any Premiere work: refuses when another session owns the connector port, checks the harness deny rules, then starts the connector and proves live that `get_status` reports the panel connected and that every denied tool is refused before reaching the server. Exit codes: 0 ready, 2 blocked, 3 not configured, 4 timeout (diagnosed as a probable modal dialog in Premiere), 5 server failed or panel not connected. Documented as a startup step in `SKILL.md`, `references/premiere.md` §1 and `references/orchestration.md`.
- **`scripts/premiere_client.py`**: a standard-library stdio MCP client for the single Premiere operator when the harness does not expose the connector tools (e.g. sub-agents without the connector: the orchestrator operates). `list`, `call` (several tools in one server session, stopping at the first tool error) and `probe`; deny list = the skill's canonical list plus the project's `.claude/settings.json` premiere-connector rules (a project can add, never remove); denied tools are refused without being sent; per-call timeouts with a modal-dialog diagnosis; server crashes reported with their stderr. `tests/test_premiere_client.py` runs it against a fake MCP server (`tests/fake_premiere_mcp.py`); no Premiere in CI.
- **`scripts/native_build.py`**: plan JSON plus graphics package specs to an editable Premiere sequence through the connector, with the production lessons verified on Premiere 26.3: linked audio/video halves removed after `overwrite_clip` (an audio overwrite brings its video onto a new top track), picture locked during audio placement, cover-fit from Premiere's own `Video Info` dimensions with the crop-anchor centre shift, Lumetri addressed by index, `ease` read back as bezier, tiered greedy track allocation with order-preserving graphics packing by `z_order` (2-frame tolerance), and a readback of every placement and of the item counts. Requires the Premiere lease and `--expect-project`; saves and removes empty tracks only when asked, after a clean readback. `--dry-run` needs no Premiere.
- **`scripts/native_finish.py`**: native export, ebur128 measurement, one gain offset on every audio track (`set_track_volume`), re-export and verify; true-peak and track-gain ceilings reduce the offset and are reported; every round is a new file and existing exports stop the run.
- **`scripts/premiere_levels.py`**: Clip Level (0 dB = 0.17783) and Hard Limiter Maximum Amplitude (1.0 = 0 dB, linear to 0 = −100 dB; 0.975 = −2.5 dB) conversions; Limit True Peak is index 7. `references/premiere.md` §6b documents the techniques and their limitations. `premiere_client.Client.call_json` parses the first of the two JSON blocks a mutation can return. `tests/test_native_build.py` runs everything against the fake MCP server, which now reproduces the linked-half behaviours and a measurable export.
- `references/creative-structures.md` §7: a reserved section for the photocopier, editorial grid and split-flap techniques, which land once validated in production.
- Default two-asset cover policy: every finished video ships with one YouTube thumbnail and one Instagram cover on real frames of the finished film, unless explicitly disabled. `references/publication.md` (sections 0, 3b, 3c: grid-safe zones, text and design rules, frame selection, local measured verification incl. OCR at phone and tile size), workflow stage 13 gate, delivery-qa checklist, SKILL.md; planned `scripts/cover_render` in the roadmap.
- `references/motion-design.md`: text on footage (shaped local ink pool plus fine contour, phone-size maths, entrances readable from frame 3, measured contrast on the real export, the OCR limit on tracked small caps) and panel-synchronised counting reveals.
- `references/sound-and-music.md`: selective score, matching several recordings into one instrument world, entries and exits on measured breaths, accents harvested from the score, rights per recording (evidence, checksums, undocumented-instrument risk, Content ID).
- `references/sound-mixing.md` §9: ducking by situation, final-level stems with a linked safety limiter as an allowed route, loudness reasoning when dialogue limits the level.
- `scripts/layouts.py`: multi-clip composition helpers for `edit_build` stacks: diptych, triptych, a sequence of three windows from one clip around a sound-event peak (anticipation → action → reaction), quad, an offset single with negative space for type, and bands and tiles for vertical films. `layouts.py check INTENT.json` validates every composition: panels stay inside the frame, do not overlap, and only one is audible.
- `frame_track.py --search`: when a crop cannot keep its subject in frame (`low`, `recompose` or `no-subject`), it scans the whole clip for the window of the same length that keeps the subject best, and reports `suggest: {at, coverage}` when it beats the current window (a suggestion can still fall below `--min-coverage`: check its coverage). Frames where the subject is lost count against a window.
- `edit_build.py`: a chapter may set its own `paper` (a ground per section); an over-card may set `delay` (seconds after the shot starts) and `track` (a second graphics layer, e.g. captions under titles).
- `references/creative-structures.md`: counting structures, motivated collage grammar (complements, the same gesture months apart, anticipation → action → reaction, event triptychs, four seasons), seasonal graphic identities, independent vertical storytelling, per-panel subject-aware framing, each with when not to use it. Linked from `SKILL.md`.
- `layouts.py count_structure()` and `layouts.py count SPEC.json`: lay out a counting film (1 single, 2, 3, 4 panels; bands and tiles when vertical, diptych, triptych and quad when horizontal) against cue markers (section lengths are whole frames from the snapped cue boundaries, so they never drift off the cues), with over-cards for the count words; warns when the count does not grow or a composition does not hold. `layouts.py check` also flags two panels on one track.
- `edit_build.py` track allocation: Premiere's XML import keeps overlapping clips on one track, so one hides the other. Overlapping shots and cards move up to the next free video track (reported as NOTE lines and in plan `tracks`), and overlapping audible sound (J-cut leads, audible tiles, music tails) gets its own stereo lane.
- `frame_track.py --key-margin` (default 24 px): eased keys stay inside the crop limit, because bezier ease overshoots between keys near the limit and uncovers black rows.
- `render_match.py --offset-scan N`: re-correlates LOW shots with the source shifted by ±N frames and reports `offset`, `motion` or `framing`.
- `references/workflow.md`: "New footage for an approved film" (inventory, duplicates, protected human corrections, replace only if better).
- `references/premiere.md` and `references/sound-mixing.md`: the clip Level scale (linear × 10^(−15/20)), the duplicate-key quirk with `set_effect_property`, HLG sources needing SDR Conform after XML import, overlapping clips on one track after import, eased-key overshoot, QA against the as-applied plan, and measuring the mix with an audio-only export before the picture render.

### Changed
- The "scrim, not outlines" line in `motion-design.md` now allows a shaped local scrim with a fine contour; the "no baked ducking" line in `sound-and-music.md` now allows final-level stems when the NLE cannot host the automation.
- `docs/roadmap.md`: planned scripts for these techniques.

The other Media Intelligence capabilities being validated in a documentary production (Apple Photos discovery by place and person, per-cut iCloud retrieval, local transcription, incremental ingestion; see `docs/roadmap.md`) are not part of 1.4.0 and move to a later minor release.

## 1.3.0 — 2026-11-30

Film Vault: copy-first permanent archive storage and restoration, with a private unified library. Apple Photos import: bring a production's originals out of a Photos library, verified byte for byte.

### Added
- **Apple Photos import** (`scripts/photos_import.py`, optional osxphotos on macOS): `inspect` a date window, album and optional keyword read-only (counts, photo/video split, total size, iCloud-only originals it would download); `import` unedited originals of exactly that selection into `00 - Source/photos/` with iCloud download, size check against the library's original size, SHA-256 manifest in `.film-editor/ingest/`, read-only files, no overwrites and idempotent re-runs; `verify` re-hashes. osxphotos is detected, never installed. `tests/test_photos.py` mocks osxphotos (no Photos library); generalised from a manual production run with osxphotos 0.78.1, with no personal material.
- `scripts/vault.py`: persistent private configuration, mounted-volume UUID and marker checks, copy-first archival manifests, relative payload paths, SHA-256 verification, conflict-safe resume, restoration, safe internal symlinks and explicit exclusion records. Archive/verify/restore never delete or overwrite projects.
- `vault.py relink`: offline prefix rewrite of media paths in a new copy of a gzip/XML `.prproj`, with a report of rewritten, unmatched, relative and missing references. Never in place, never on the vault; not a Premiere reopening test.
- `vault.py reclaim-plan` / `reclaim-apply`: read-only plan of files byte-identical to a verified envelope (size + SHA-256, `.prproj` references marked, logical bytes and APFS caveat), excluding project files, auto-saves and referenced media (matched case- and Unicode-insensitively) by default (`--include-project-media`, `--project-root`), then application confirmed by an HMAC token keyed in FILM_EDITOR_HOME that re-verifies the vault copy and then the local file and stat immediately before each move, uses the source volume's Trash (`--trash-dir`), skips cross-device files, deletes only with `--permanent`, and journals each action. Vault drives need hard links (APFS/HFS+/ext4; not exFAT).
- Operations journal (`vault-operations.jsonl`) for archive, verify, restore, relink, reclaim and Takeout import; `vault.py ops` lists interrupted or failed operations. Clearer disconnect, unmounted-folder and swapped-marker messages; mid-operation drive loss is reported as resumable.
- `takeout_batch.py --vault-envelope`, persistent per-part tracker, metadata-only later parts reconciled onto earlier films with conflicts recorded (a record with a conflicting video ID or filename contributes nothing), completeness kept after imported ZIPs are moved, and checksum duplicate detection across parts.
- Archives may not be created inside another envelope; restore stages temporary files inside the destination; the vault catalogue is written atomically.
- Read-only Premiere gzip/XML dependency reporting, with offline-reference limits kept distinct from live relinking and reopening.
- `scripts/takeout_batch.py`: stable completed-part observations, partial-download exclusion, integrity-checked incremental Takeout imports, cross-part metadata reconciliation and explicit expected-part completeness.
- `scripts/vault_catalogue.py`: a local portal connecting archived productions, final exports and historical-film records while preserving project catalogues.
- Vault guide, agent workflow, natural-language examples, capability status and focused synthetic safety/round-trip tests. Personal volume identities, paths, media and migration evidence remain local.

### Safety and limits
- Copy and verification precede any local-cleanup proposal; local removal needs explicit director approval. All originals, Takeout ZIPs and active productions are protected.
- A vault is archival storage, not an independent backup. Logical byte totals and APFS allocated estimates are reported separately from measured physical recovery.
- Production-specific verification reports hold actual migration evidence; no live Premiere reopening, automatic external-dependency consolidation or browser-playback claim follows from offline tests.

## 1.2.0 — 2026-11-30

YouTube Archive & Creative Remastering: revisit, restore and remaster films you already published. Every new tool is standard-library Python plus ffmpeg; yt-dlp and a YouTube Data API key are optional and detected.

### Added
- **Google Takeout import** (`scripts/takeout_import.py`): inspect every ZIP before extraction, CRC/path validation, storage budget, byte-preserving imports, SHA-256 deduplication, ffprobe characteristics, supported JSON/CSV metadata reconciliation, unresolved assets, real-frame thumbnails and a resumable local manifest with production/edition fields. ZIPs and originals are retained; unknown metadata remains unknown.
- **Standalone visual film catalogue** (`scripts/archive_catalogue.py`): local thumbnails/previews, search, sorting, year/category/quality/status filters, metadata-based collections, details and archive/progress statistics; no external CDN or analytics. Empty archives show a truthful empty state.
- Focused synthetic Takeout and catalogue tests, plus a complete Takeout-first end-user guide and release notes. No personal fixtures are included.
- **Archive discovery** (`scripts/yt_archive.py`): channel URLs, @handles, playlists, videos, IDs and collections, validated and rebuilt into canonical URLs. Metadata only, from yt-dlp, the YouTube Data API (your key) or saved JSON: dates, durations, resolutions, codecs, frame rates, audio formats, captions, chapters, the most-replayed heatmap, licence. Pagination, incremental scans, per-video caching, duplicate and re-upload detection, graceful partial failure, a persistent manifest in `FILM_EDITOR_HOME/archives/youtube/`, search and filters, ranked remaster / restoration / reels / director's-cut recommendations with reasons, and selection into a project.
- **Source recovery and acquisition** (`scripts/yt_acquire.py`): source priority (camera originals → project or master → Studio/Takeout → YouTube); read-only search of folders you name by name, date, duration, frame dHash and loudness-envelope fingerprints; imports in place or as APFS clones; authorised YouTube acquisition of the best streams without re-encoding (non-DRC audio, SDR unless asked, MP4 when the codecs allow), verification (duration, decode, sha256), provenance, read-only sources, retries, resumable and idempotent fetches that never overwrite. A recorded authorisation, scoped to channels, is required; DRM, private, members-only and sign-in-only videos are refused; browser cookies are never used.
- **Assessment and remastering** (`scripts/remaster.py`, reusing `analyze_footage.py`, `reference_fingerprint.py`, `music_analysis.py` and `edit_build.py`): a measured assessment (shots and pacing, exposure, colour balance and consistency, saturation, sharpness, noise, blocking, interlacing, shake, loudness, clipping, noise floor, strong and repetitive moments, 9:16 and 1:1 windows, optional OCR) with the editorial sections; **faithful restoration, creative remaster and director's-cut** plans with enforced mode rules and lineage; labelled FFmpeg previews (before/after split, short experiments, recomposed vertical and square editions; tested on 16:9, 4:3, vertical and silent sources); Premiere packages (FCP XML for a clean original reference and versioned remaster sequences, plus a planned premiere-connector apply list with bins, editable Lumetri, audio, markers, frame checks and export); a mezzanine only when Premiere needs one.
- `references/youtube-remastering.md` (routing for natural-language requests, progressive analysis, sources, modes, previews, Premiere, social editions, limits), `docs/youtube-archive.md` and a README section.
- `tests/test_youtube.py` (24 cases, also in CI): YouTube mocked (fake yt-dlp, mock Data API on 127.0.0.1), Premiere simulated (apply lists checked against the allow and deny lists), media steps real on synthetic clips.

- Cached, checksum-linked browser-only H.264/AAC proxies for less portable codecs (`scripts/archive_previews.py`); catalogue labels reduced-resolution previews and retains originals. Real synthetic cache/preservation regression.

### Verified
- Takeout and catalogue verification is reported by the focused tests and local production checkpoint; personal archives and results remain outside this repository.
- Historical branch smoke record: end-to-end on an openly licensed film (Big Buck Bunny, © Blender Foundation, CC BY 3.0, official upload), in a scratch folder: discovery, selection, a 1080p acquisition with full decode verification and provenance, deep assessment, faithful and creative plans, previews passing `verify_export.py`, Premiere package generation, and source preservation by hash. Not verified: applying the package in Premiere.

### Improved
- `SKILL.md` routes published-film requests; `references/storage.md` names `00 - Source/` as permanent source; integrations, compatibility, architecture, privacy, workflows, troubleshooting and roadmap updated.

## 1.1.0 — 2026-11-28

Production capabilities validated in two personal productions, generalised and tested on synthetic media. No private media, names or production data were moved; every new tool is optional and local.

### Added
- **Subject identity per used window** (`scripts/subject_qa.py`, `scripts/vlm_client.py attrs`): attribute evidence on face crops (child or adult, age, glasses) compared with role profiles gives per-window verdicts (P-strong, P-likely, P+S, S-only, adults, no-face). Identity recognition by a VLM and by generic embeddings was measured as unreliable and is documented as not to be used.
- **Authoritative director corrections**: an append-only, protected corrections log applied after the rules; a protected entry is replaced only with `--supersede`.
- **Subject-relevance QA for a cut** (`subject_qa.py qa`): per-shot verdict summary; fails on protagonist shots that are sibling-only or adults-only, warns when too much is unverified.
- **Whole-shot visibility and subject-aware reframing** (`scripts/frame_track.py`, `scripts/vision_dense.swift`): coverage over the whole window with the upper-body rule, a "recompose" verdict below threshold, tracking without stale boxes, leading gaps held at the first detection, smoothing, a speed limit, at most four eased keyframes, and asymmetric band crops with a compensating position.
- **Audio-event-driven discovery** (`scripts/sound_events.swift`, `scripts/action_events.py`): cheer onsets with an attempt-make-reaction window (onset −3.0 s to +1.6 s), laughter moments, optional motion energy, and a drafted accelerating montage run.
- **Intent-to-XML builder** (`scripts/edit_build.py`): plan, FCP7 XML with centre-only Basic Motion, edit list and native position/crop operations; stack tiles for diptychs and triptychs, J-led sound (`a_lead`), delayed picture (`v_delay`), per-shot peak cap, music offset, ducking and fades, a card track. **Source-duration validation**: out-points past the media end are never written, and `--validate` checks an existing plan.
- **Shot-by-shot render matching** (`scripts/render_match.py`): each shot correlated with its source as planned, with asymmetric top/bottom and left/right crops and interpolated keyframed positions, plus an **edge scan** for black or letterbox borders where the shot should fill.
- **Polite shared local VLM client** (`scripts/vlm_client.py`): waits for idle slots, waits while the server is unreachable, retries with backoff, never caches error answers; `ask`, `scan` (focused per-frame questions for eyelines, cutaways and event checks) and `attrs`.
- **Single-pass frame sampling** (`scripts/frame_sample.py`): one decode pass per clip on a time grid, VideoToolbox first on macOS.
- `references/subject-and-action.md`: identity, corrections, subject QA, visibility, reframing, sound-event discovery, sports montages, eyelines and cutaways, compositions, sound bridges, the local VLM, and operational lessons (pid files instead of `pkill -f`, SQLite WAL copies).
- `tests/test_production.py` (also in CI): synthetic regression tests for all of the above, with the VLM server mocked on 127.0.0.1.

### Improved
- `references/premiere.md`: FCP XML Basic Motion centre is unreliable (write centre only, position natively and read back); keyframed Position with ease verified; the duplicate volume-key quirk; rotated phone clips that import unrotated; A/V links lost on XML import; `overwrite_clip` creating a new audio track; non-16:9 sources; delayed stack tiles; source ranges inside the media.
- `references/delivery-qa.md`: shot content and framing, subject relevance and source ranges join the checklist, with a section on shot-level QA from the plan.
- `references/sound-design.md`: natural sound emphasis and sound bridges. `references/environments.md`: lessons from an ownership transfer between productions. `references/footage-analysis.md`, `references/capability-matrix.md`, `SKILL.md` (routing and two rules), README and docs updated.
- `verify_export.py` usage says that `--black-ok` is repeated per range.

### Deferred
- Paper-edit intent language, edit reverse-mapping, shared originals between productions, placeholder-safe selection matching, sibling-role import, a `motion_render` arc layer, and session-status improvements from the ownership transfer: see `docs/roadmap.md`.

## 1.0.1 — 2026-11-28

Documentation, identity and repository standards, plus an audio-comparison fix. References, templates, adapters and the installer are unchanged.

### Added
- Film Editor identity by Lamadrid Labs: the mark (`docs/branding/mark.svg`, `mark-light.svg`), a social-preview image and its HTML source, and brand notes.
- Documentation for people in `docs/`: getting started, workflows, architecture, integrations, compatibility, privacy, troubleshooting and roadmap.
- `CONTRIBUTING.md`, `SECURITY.md`, issue and pull-request templates, and Dependabot for GitHub Actions.
- An example project (`examples/project/CLAUDE.md`).
- Tests: an end-to-end smoke test on synthetic media (`tests/test_smoke.py`, also in CI), a relative-link check for all docs, and a version-consistency check between `SKILL.md` and this file.
- Installation through the Skills CLI documented and tested (`npx skills add rikilamadrid/film-editor -g -a claude-code`, skills 1.9.1).

### Improved
- The README is rewritten around what the skill does today: verified capabilities with their status, quick start, example prompts, architecture, integrations, compatibility, and privacy and safety.
- `SKILL.md` metadata names the author (`metadata.author`).
- The publication scan's email pattern no longer mistakes package versions such as `name@1.2.3` for addresses.

### Fixed
- `audio_qa.py compare` no longer reports a band (low, low-mid, presence, air) as different when it sits more than 40 dB below the section's loudness in both files. Near the floor a few dB of change is noise, not an audible difference; this was a false "more low end" on Ubuntu's ffmpeg 8.0.
- `audio_qa.py --self-test` generated its noise signals without a seed, so the same code could pass on one run and fail on the next. All generators are now seeded, and a failing gain-matched comparison prints the notes behind it.

## 1.0.0 — 2026-11-28

First public release, extracted from a private production setup and generalised for any director.

### Kept from the production skill
- The 13-stage editorial workflow with its gates, the craft, sound, colour, motion-design and delivery references, and the capability matrix with verified/unverified status for each technique.
- Scripts: footage analysis, music and beat analysis, audio profiles and QA, FCP XML audio sequences, export verification, storage tiers, reference fingerprinting, the Swift motion-graphics renderer and OCR, and the session guard (register, leases, handoff, project adapters).
- Safety rules: read-only originals, backups and duplicated sequences, checkpoints, the ten-tool deny list, the single Premiere editor lease, and verification before any claim of success.

### Changed
- Layout follows the Agent Skills specification: `references/`, `assets/templates/`, `assets/harness/`. The frontmatter uses only specification fields and passes `skills-ref validate`.
- The director is no longer a named person. A name can be recorded in `~/.film-editor/working-preferences.md`. Private project details, names, measurements and paths were removed or turned into generic lessons.
- Connector adapters are now templates. `session.py connector` records this machine's prmcp paths in `~/.film-editor/connector.json` (or `FILM_EDITOR_CONNECTOR_NODE`/`_SERVER`), and `link` renders them. Without a connector, `link` reports `NOT SET` (exit 3) instead of writing a broken adapter.
- `link` accepts a skill link that reaches the skill through an install symlink.
- Scripts that need ffmpeg report a missing dependency clearly instead of crashing. `audio_xml.py` and `music_measure.py` print usage with `--help`.
- `test_session.py` no longer reads a private project. A real handoff log can be replayed with `--real-log FILE`.

### Added
- `install.sh` with install, update, uninstall and status. It is symlink-only and idempotent, never deletes, and moves an existing install aside only with `--replace-existing`.
- `tests/test_skill.py`: specification and frontmatter checks, reference links, stdlib-only imports, script `--help`, Swift parse, missing-ffmpeg and missing-connector behaviour, adapter rendering, project path safety, installer round trips and a publication scan.
- GitHub Actions: validator, tests and secret scan.
- A "What is required" section in `SKILL.md`: what the skill does without the connector, and that an FFmpeg sketch never replaces a Premiere edit.
