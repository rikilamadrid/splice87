# Storage and asset lifecycle

SPLICE87 manages its own disk footprint, and keeps bulky material on the Film Vault rather than the internal SSD. Housekeeping is part of production, not an emergency for the director. There is no daemon: `scripts/storage.py` runs only at the points below, from any harness (Claude Code or Codex) under any account.

## Production start (mandatory)

`python3 scripts/storage.py preflight --project <root> [--production <other root> ...] [--minutes M]` at every
production start (`session.py startup` runs it as its step 4 and prints the result). Read-only. It reports:

- **free space, internal and external, from `statvfs`** (what the filesystem can allocate). Never judge space with
  `du`: APFS clones and shared extents (for example browser code-sign clones) make `du` totals far larger than what
  is really allocated;
- **the Film Vault**: registered, mounted, and its volume UUID and marker matching `FILM_EDITOR_HOME/vault.json`
  (the same identity check as `vault.py`); a swapped or reformatted drive is a blocker, an unplugged one a note;
- **an estimate of what the production still needs**: allocated source media × the policy's multipliers
  (`intermediates`, `graphics`, `exports`), plus a delivery estimate with `--minutes`; compared with what the vault
  (or the internal volume above critical) can take;
- **large duplicates** across the productions given, and against the vault: grouped by size first, then SHA-256
  only within same-size groups; hard links and clones of one inode count once; nothing is removed;
- **scratch, cache and staging paths**: whether `paths.media_cache`, `paths.scratch` and `paths.staging` are set in
  the policy, whether Premiere's media cache sits in an internal default folder, and whether the scratch-disk and
  preview locations recorded in the project's `.prproj` match. Read-only: `set_scratch_disks` is denied to
  agents, so the report says what the director should change (File > Project Settings > Scratch Disks;
  Settings > Media Cache).

- **finished productions on local storage**: a `lifecycle:` note for every production in the production roots
  that is Approved, in Local cleanup or Archived by exception and still occupies it (`references/lifecycle.md`).

- **offline references** per main project: referenced media not on disk, counted apart from backups and
  auto-saves. A project can legitimately reference files that were cleaned on purpose, so this is a note, never
  an error; a relocated file whose vault is not mounted is named as such.

`storage: READY`, or `RESTRICTED` with the reason (exit 2). Restricted does not stop editing; it stops
disk-intensive jobs (below).

## Production storage roots

Productions can live in several places: the internal disk, a fast external SSD, an archive drive. They are listed,
in priority order, in `~/.splice87/storage-roots.json` (example with placeholder paths:
`assets/templates/storage-roots.example.json`); each root has `path`, `kind` (`internal` or `external`), an optional
`volume_uuid` (the drive must carry it), `min_free_gib` (a floor) and `role` (`active-productions`, `archive`, or `scratch` for job scratch, below).
Without the file, the storage policy's `production_roots` are the roots, so existing productions keep working
unchanged. Every active root is also a policy production root: lifecycle, cleanup, relocation and this preflight
accept productions under any of them.

```sh
python3 scripts/production_roots.py list               # mounted? UUID? free space? writable? (cached perf, if any)
python3 scripts/production_roots.py resolve "My Film"  # where it lives; refuses duplicates ("My Film 1", "/Volumes/X 1")
python3 scripts/production_roots.py default            # where a new production goes: first available active root above its floor
python3 scripts/production_roots.py perf studio-ssd    # explicit only: bounded write/read + small-file test, self-cleaning
```

**Drive-disconnection protection.** An external root whose drive is not mounted, carries another UUID, or has a
same-name twin mounted (`/Volumes/X 1`, created by macOS when a stale folder sits on the mount path) is
`unavailable`. Never replace it with a folder of the same name on the internal disk, and never create a mount path.

- `session.py startup` refuses Premiere work (`NOT READY`) for a production on an unavailable root, before anything
  else; `storage.py preflight` blocks on the production's own root and notes other unavailable roots and roots
  below their floor; `lifecycle.py status` shows an unavailable root as such, not its productions as gone.
- The storage gate refuses every render, export, package, import, extraction or download that targets an
  unavailable root; `--storage-override` does not lift it.
- `splice.py doctor` lists every configured path (storage-roots.json roots, `vault.json` root, the storage policy's
  `paths`, `production_roots` and `job_scratch_root`) that is missing. With `--deep` it also asks where each recorded
  volume UUID is mounted now: a volume renamed with the same UUID is reported with the path to use under its new
  name. It only suggests; the configuration is never rewritten automatically.
- Long jobs call `storage.py watch --project <root> [--need-gb N]` (or `production_roots.watch()`) between steps:
  exit 2 means stop at the last verified step, reconnect the drive, check `production_roots.py list`, then resume
  (builds and exports resume from their journals). If the drive went away mid-write, treat the last file as
  unverified and re-run its verification before going on.
- Unplug a production drive only when no session holds a lease on a production on it and Premiere has closed its
  projects; eject it from Finder first.

### Resume after an unexpected disconnect

**What `native_build.py` does.** At startup it pins the production directory and every removable volume the build
reads or writes. Paths are resolved first and each volume is classified by what the system says about it (device,
mount point, and `diskutil info` Internal/Removable/Ejectable where available), not by a `/Volumes/...` prefix: an
alias of the internal disk in `/Volumes` is followed, never treated as a drive; a plain folder in `/Volumes` that is
not a mount point is a stray left by a disconnected drive and refused. Registered roots must carry their registered
UUID.

- **Startup refusal (exit 2).** A registered root unavailable or with another UUID, a stray folder, a malformed
  `storage-roots.json` (exit 1): nothing was sent to Premiere and there is nothing to reconcile. Fix the cause and run
  the same command again. Productions without a `storage-roots.json` are unaffected.
- **Mid-run pause (exit 8).** The pinned identities are compared before every connector request and about once a
  second while a reply is awaited; the volume UUIDs are re-read before requests (at most every 5 s) and always before
  `save_project`, so a different drive mounted at the same path is caught. Detection is not instantaneous: a change
  is seen at the next check (up to about a second while waiting), and **a request already sent can still take
  effect**. On a stop nothing more is sent, the application is left open, the journal and the last verified save
  are kept, and the pause is recorded: `.film-editor/storage-pause.json`, a `storage-pause` journal record and
  progress phase `paused-storage` when the production directory is still the one pinned at start; otherwise nothing
  is written into it and the marker goes to the data home (`storage-pauses/`), and stderr says so.
- **No automatic save after a stop**, even when only a source volume went away and the production directory is
  intact. The last verified save is the recovery point; a save at that moment could replace it with a state that
  has an unconfirmed request in it, or be sent while Premiere shows a Link Media dialog. The unsaved edits stay in
  the open project for the operator, and every journaled step is replayed or reconciled by `--resume`.
- **Resume is gated.** While a pause is recorded, `native_build.py` refuses (exit 2, nothing sent) and lists the
  checks below. `--resume --storage-verified` re-verifies the volumes, checks that every original media path exists
  and matches the UUIDs captured when the build paused. A different volume or an unverifiable original UUID keeps
  the pause in place. The command checks portable-manifest sizes and SHA-256 for the build's inputs and reports
  unverified identities when that evidence is absent. Unrelated archived entries do not block recovery. Save and
  export through the Premiere client remain blocked while the pause is recorded. Accepted evidence is saved in
  `storage-pause.<time>.verified.json`.

**Recovery workflow (the skill runs it; the director makes one click).**

1. **Diagnose, read-only.** System uptime, the application's process ID and start time, the drive's mount time,
   the pause marker and the journal's last records. Establish whether the application restarted, whether the drive
   remounted, and which request (if any) was pending.
2. **Verify volume identity.** `python3 scripts/production_roots.py list`: every registered volume available at its
   original path with its registered UUID. A matching folder or volume name proves nothing.
3. **Verify the media.** Every media path referenced by the last saved project exists at its original path
   (`python3 scripts/portability.py audit --project ROOT`); where a portable manifest exists, sizes and SHA-256
   match. A missing or different file stops the recovery: never relink by file name alone.
4. **Back up the last save before anything else.** Copy the last verified project save and record its SHA-256 next
   to the copy; verify the copy's checksum.
5. **The director's one click.** After a remount Premiere can mark items offline although the files exist and show a
   Link Media dialog. The director presses **Cancel** in it. Never **Locate**; never save while that dialog is open.
6. **Reopen through the supported path.** `app_lifecycle.py quit --project ROOT`, then `app_lifecycle.py ensure` (or
   `session.py startup`). Never send keystrokes, never force-quit or signal a protected application, never bypass
   a macOS permission prompt. If Accessibility or Automation permission is missing, report that plainly and stop.
7. **Read back.** The project's online and offline media counts from the connector: every expected item online.
8. **Reconcile.** Compare the project's snapshot (sequence, timeline) with the journal's applied ledger: a step
   with a receipt is verified, a pending one without a receipt stays unconfirmed (`--resume` reconciles or refuses
   it; if it cannot, keep the partial sequence and recover from the verified checkpoint or build a new version).
   Then `native_build.py ... --resume --storage-verified`.
9. **Gate specialist work on completeness.** No render, export, conform or specialist pass until the readback shows
   every item online and the reconciliation is clean.

For bounded read-only diagnostics on macOS and Linux, use
`python3 scripts/run_status.py run --timeout SECONDS -- COMMAND ...` (macOS has no `timeout` command; scripts use
Python-level timeouts). The wrapper stops its own command group. A timeout around a connector mutation leaves the
application-side outcome unknown and requires readback.

## Moving a production to another root

`scripts/production_migrate.py` moves a production between roots (internal to an external SSD, one drive to another)
copy-first; it never modifies, moves or removes the source. The copy is `DEST_ROOT/<name>` (`--as NAME` to rename);
`DEST_ROOT` must exist and, when it is a configured root, be available.

```sh
python3 scripts/production_migrate.py plan    "<SRC production>" "<DEST root>"   # read-only
python3 scripts/production_migrate.py copy    "<SRC production>" "<DEST root>"   # SHA-256 verified, resumable
python3 scripts/production_migrate.py rewrite "<SRC production>" "<DEST root>"   # in the copy only
python3 scripts/production_migrate.py verify  "<SRC production>" "<DEST root>" [--allow-external PREFIX ...]
```

1. **plan** reports files, logical and allocated size, free space against the destination's floor, symlinks, live
   leases, and every absolute path pointing inside SRC: `.prproj` media paths (gzip XML, vault.py's reader) and other
   SRC strings in it (scratch and preview paths), build plans, graphics specs, journals and call logs
   (`editing/build/**`), `graphics/**/INDEX.json`, scripts, manifests, `.film-editor/**` records and any other text
   file. Show it to the director before copying.
2. **copy** writes each file through `.partial` with fsync, compares SHA-256 of both sides, then renames; the manifest
   (`DEST/.film-editor/migration/manifest.json`) lets an interrupted copy resume. The destination root is re-checked
   between files. A project or Premiere lease held by a live session refuses the copy: hand off first, or pass
   `--checkpointed` when the director confirms the project is saved and checkpointed.
3. **rewrite** changes absolute SRC paths to DEST paths in the copy (exact prefix on a path boundary, also
   JSON-escaped, URL-encoded, XML-escaped and NFD forms), `.prproj` copies through vault.py's offline relink, and
   links whose absolute target is inside SRC. Links pointing outside the production stay as they are; files in source
   folders (`01 - Footage`, `00 - Source`, ...) are originals and are never rewritten. Each changed file keeps
   `<file>.pre-migrate`. The project lease is re-issued at DEST: none is carried, the generation counter continues
   from SRC's and a `migrated` event is logged, so the next claim at DEST takes a fresh generation.
4. **verify** re-hashes the copy, checks that every media path in the migrated projects and build plans exists under
   DEST or is an allowed external path (`--allow-external`, configured roots, the Film Vault), that nothing still
   points into SRC, and that SRC has not changed since the copy (if it has, copy, rewrite and verify again). It writes
   `DEST/.film-editor/migration/report.md`.

Offline verification is not a Premiere test. After `verify` passes, the **root operator** runs `session.py startup
--project <DEST>` and opens, edits, renders and exports the migrated project in Premiere; the tool never does. The
source stays where it is: removing it is the director's decision, through `cleanup.py`'s plan, approval and apply
flow (`references/cleanup.md`), and only after that Premiere test.

## Policy and tiers

`FILM_EDITOR_HOME/storage-policy.json` (or the file named by `FILM_EDITOR_STORAGE_POLICY`); every key is optional
and merged over the defaults:

```json
{
  "tiers_gb": {"healthy": 80, "warning": 60, "restricted": 40, "critical": 25},
  "refuse_at": ["restricted", "critical"],
  "external_min_free_gb": 25,
  "estimate_multipliers": {"intermediates": 1.0, "graphics": 0.5, "exports": 0.3},
  "production_roots": ["/path/to/the folder holding the productions"],
  "protected_productions": ["A production relocation never touches"],
  "vault_destinations": {"My Film": "Travel/My Film/data"},
  "vault_default_destination": "Productions/{production}",
  "relocate": {"min_mb": 20, "recent_minutes": 15, "select": ["exports/", "editing/experiments/", "..."], "never": ["..."]},
  "paths": {"media_cache": "/Volumes/Vault/Cache", "scratch": "/Volumes/Vault/Scratch", "staging": "/Volumes/Vault/Staging"},
  "intermediate_max_age_days": 14,
  "hygiene_age_days": 1,
  "job_scratch_root": "/Volumes/Vault/Jobs",
  "os_floor_gb": 30
}
```

`os_floor_gb` (default 30) is the internal free space that no override ever goes below (see "Owner-authorised
storage override"). Set the tiers to your reserve: a 100 GiB internal reserve is `restricted` and `critical` at 100.

| Tier (internal volume) | Free | Action |
|---|---|---|
| Healthy | ≥ 80 GB | none |
| OK | 60–80 GB | normal work, routine post-export housekeeping |
| Warning | < 60 GB | lean renders; plan relocation to the vault |
| Restricted | < 40 GB | **disk-intensive jobs refused**; relocate and clean up now |
| Critical | < 25 GB | **disk-intensive jobs refused**; relocate and clean up now, and tell the director |

## The storage gate

Disk-intensive jobs call the gate before writing anything: exports (`native_finish.py`), renders
(`remaster.py preview|build|mezzanine`), imports (`native_build.py` with packages or stills, `yt_acquire.py import`),
downloads (`yt_acquire.py fetch`) and archive extraction (`takeout_import.py import`, `takeout_batch.py import
--project`). A graphics-package generator, or any other script, calls
`storage.py gate --job package|render|export|import|extract|download|scratch --target <where it writes> [--need-gb N]`
(`scratch` is what `scratch.py` job folders run, with their budget as the need).
On the internal volume the job is refused at `refuse_at` tiers, or when `--need-gb` would leave less than critical;
on an external volume, when it would leave less than `external_min_free_gb`. The refusal says how to recover. Every
entry point accepts `--storage-override`, used only when the director explicitly says to run anyway; the run then
says it was overridden. No override (the flag or the owner's record below) ever takes the internal volume below the
OS floor (`os_floor_gb`, default 30 GiB) or admits a job whose `--need-gb` exceeds free space minus that floor.

## Owner-authorised storage override

The reserve (the `restricted`/`critical` tiers) is the default operating policy for every production. The owner can
lift it for one production. When the owner explicitly authorises a production to continue below the reserve
("continue this film below the 100 GiB reserve", "go ahead, ignore the storage reserve for this film"), record it once
and resume production:

```sh
python3 scripts/storage.py authorise-override --project <root> --by "<owner>" --basis "<the owner's words, quoted>" \
    [--ledger-id R42] [--expires YYYY-MM-DD]
python3 scripts/storage.py show-override   --project <root>          # the record, free space and the floor
python3 scripts/storage.py revoke-override --project <root> --reason "..." --by "<owner>"
```

- **Recognition.** The words must authorise (authorise, override, continue, proceed, go ahead, keep going ...) and
  name storage (reserve, disk, space, GiB ...) without negating it. Words that do not read that way are not recorded
  unless you pass `--explicit` because they do authorise it. Never infer an authorisation the owner did not give.
- **Ledger.** It writes a hard `other` requirement to the production ledger (`editing/brief.json`, through
  `intent.py`) whose target names the record, or cross-references an existing entry with `--ledger-id` (as R42 in a
  production that recorded the words by hand). `intent.py check` reports it as operational, never as something to
  find in the picture. Then it writes `<root>/.film-editor/storage-override.json` (scope `internal-reserve`, who,
  the quoted basis, when, optional expiry, ledger ID, history).
- **Scope.** It applies automatically, with no flag, to every job whose target lies in that production, or whose
  target lies outside every production and whose project (or `$SPLICE87_PRODUCTION`) is that production:
  `storage.py gate`/`gate_or_exit`/`watch`/`status`/`preflight`, `scratch.py` (`--project`), `heavy_queue.py`
  admission, `native_build.py`, `native_finish.py`, `session.py status` and `startup`, the orchestration plan and
  its worker briefs, and `splice.py run`/`resume`. A target inside another production follows that production's
  own record or the reserve; a record copied into another production is invalid. It lifts only the internal reserve:
  an external volume's minimum and a production root's floor still apply.
- **Reporting.** The gate prints `storage: OVERRIDE (authorised by <owner>, <date>, ledger R42) — ...`; preflight prints
  `storage     : OVERRIDE (owner-authorised by ...) — internal X GiB, floor 30 GiB` and exits 0. An authorised
  exception is not a failure and not BLOCKED.
- **Behaviour.** Once recorded, agents resume: they do not ask for the same authorisation again, wait for storage
  recovery, start watchers or invent administrative blockers. Free space is still measured on every gate; the OS floor
  still refuses (`os_floor_gb`), and so does a job whose estimated need exceeds free space minus the floor. Escalate
  only a genuine new technical risk (the floor reached, a drive lost, a write failing).
- **The floor and the tiers.** The OS floor applies only to overridden jobs; a job under the default policy is
  already held back by the reserve. With the shipped default tiers (critical 25 GB) that means an overridden job
  stops at 30 GiB while the default policy allows down to 25: set your tiers above the floor.
- **End.** `revoke-override` (or the expiry) restores the default at once; the record keeps its history and the ledger
  entry is withdrawn. Productions without a record behave exactly as before.

**Vault-first placement.** With a Film Vault registered, Takeout downloads and archive extraction, and YouTube
acquisitions (`extract`, `download`) onto the internal volume are refused, also while the vault is unplugged
(connect it): stage them on the vault (`takeout_batch.py --vault-envelope`, or a production folder on the vault).
Finished productions, graphics packages, intermediate renders, proxies, transcodes and experiments belong on the
vault too; relocation moves them there. Originals (source folders, Takeout ZIPs and their byte-identical media)
are read-only and never moved by default: they move only when the director lists their folder in both
`relocate.select` and `relocate.originals_allowed`, which keeps their manifest paths valid through the link while
the vault is mounted.

## Relocation to the vault (plan, then apply)

`storage.py relocate-plan --project <root> [--project <root> ...] [--out FILE]` is read-only: it lists the files in
the policy's `relocate.select` folders (exports, experiments, art and approved graphics packages, renders, proxies
and transcodes) at or above `relocate.min_mb`, each with its vault destination (`vault_destinations`, else
`Productions/<production>`). It skips protected productions, anything a `.prproj` references in this production
or any production under `production_roots` (gzip XML), files modified in the last 15 minutes, `relocate.never`
paths, a destination that already holds a different file, and reports `.relocating` leftovers of an interrupted run.

`storage.py relocate-apply --plan FILE --yes [--limit N]` does not trust the plan: each destination must lie in the
connected vault and equal the policy's, each source must lie in its production and still be selected, and the
symlink, size, references, open files (`lsof`; if they cannot be checked, nothing moves), age and protection are
checked again. It first recovers interrupted runs (an aside file whose link is in place and whose vault copy
matches is removed; one whose original path is empty is renamed back; anything else is left for the director).
Then for each file: copy to `<dest>.partial`, fsync (`F_FULLFSYNC` on macOS, so the drive's own cache is flushed),
rename; a failed copy (full or unplugged vault) removes the partial and stops; SHA-256 of both sides, the vault
copy read past the page cache where the OS allows (a mismatch removes the fresh copy and stops, the original
untouched); rename the original to `.relocating`, create the symlink, verify it resolves to the vault copy at the
same size (otherwise roll back and stop); only then unlink the original. Every step is logged to
`FILM_EDITOR_HOME/storage-relocations.jsonl`. The vault must be the one the plan was made for, connected, with room
to spare. Present the plan to the director before applying; a relocated file stays usable through its link, but
only while the vault is mounted.

## Periodic hygiene

- `storage.py inventory [--project <root> ...]` (default: every production under `production_roots`): allocated
  bytes per production and per kind (source, Takeout, exports, experiments, graphics packages, proxies and
  transcodes, intermediate renders, Premiere files), the largest files, and how many are already relocated links.
- `storage.py plan --project <root> --older-than-days N`: the housekeeping plan below restricted to reproducible
  intermediates, renders and caches that are unreferenced and untouched for N days; applied with `apply` as usual.
- `storage.py hygiene [--older-than-days N]`: stale browser code-sign clones (left by unclean exits during browser
  automation; mostly copy-on-write, so they cost little but inflate `du`) and agent scratch folders not modified for
  N days. Report only; `--remove --yes` removes those with no file open inside them (`lsof +D`), and clones only while the
  browser is not running. Clones are a measurement hazard more than a space problem: removing over a hundred stale
  ones in production recovered under 0.1 GB, while `du` had counted them in the hundreds of GB. Every removal
  reports free space from `statvfs` before and after: that difference, not `du`, is what was recovered.
- `storage.py archive-dirs --dest <vault folder> DIR ... --yes`: archives agent scratch folders worth keeping to the
  vault, copying every file with a per-file SHA-256 check and removing the local folder only when all verified; it
  refuses a folder with an open file or a write in the last 12 hours.

## Job scratch (intermediates)

Intermediates (simulation renders, test stems, frame dumps, filter scripts) go into a budgeted job folder that is
removed when the job ends, never loose into a session scratchpad. A mix simulation once left 230 full-length 48 kHz
32-bit float stems (14 GB) in a scratchpad and blocked renders; measuring needs no stored stems at all
(`audio_qa.py mix`, `sound-mixing.md` §8).

- Python: `with scratch.job_dir("sim", budget_gib=2) as d:` runs the storage gate (job `scratch`, needing the
  budget) before creating the folder, `d.check()` between steps raises `BudgetExceeded` past the budget (pass the
  bytes about to be written to check before writing), and the folder is removed on exit, also on an exception,
  unless `keep=True`. `d.peak_bytes` is the largest size it reached; the exit prints it.
- Shell: `scratch.py run --name sim --budget-gib 2 -- COMMAND ...` gives the command `$SPLICE87_JOB_DIR`, polls its
  size every second, stops the command past the budget (exit 3) and removes the folder afterwards (`--keep` keeps it).
- `scratch.py report [--json]`: the largest job folders (marking orphans whose process is gone) and the largest
  harness scratch folders (`/private/tmp/claude-*/**/scratchpad`). Report only: another session's scratch is never
  touched; stale folders go through `storage.py hygiene`. `session.py status` prints the one-line summary.
- Root: `$SPLICE87_SCRATCH_ROOT`, else the first `scratch` role root in `storage-roots.json`, else the policy's
  `job_scratch_root`, else `$TMPDIR/splice87-jobs` (the internal disk; `splice.py doctor` warns about it). A
  configured scratch root that is unavailable (drive not mounted, another UUID, folder missing) refuses the job
  (exit 2, not overridable); scratch never falls back to the internal disk in its place. `scratch.py root` prints
  the root and where it comes from.
- A drive that is mounted but slow is not unavailable. When `diskutil info` times out on a busy USB drive (a render
  reading it), the volume UUID check retries with backoff (15 s, then 30 s), then confirms the volume without
  diskutil: by the mount fingerprint recorded the last time its UUID was read (mount point, device number, size;
  `FILM_EDITOR_HOME/state/volume-identity.json`; also the volume root's inode and creation time). With no such record,
  only a job scratch root (disposable, self-deleting folders) may continue on its mount alone (a real mount at the
  configured mount point, not the internal disk, no same-name twin), with its UUID reported as unverified, never
  assumed; a production root is refused until diskutil answers. A remounted drive with no fresh UUID, a twin, or a
  different UUID is still refused.
- `scratch.py run --project <root>` (or `$SPLICE87_PRODUCTION`) applies that production's owner override to a job
  folder on the internal disk; the OS floor still refuses.

## When to check

| Moment | Command |
|---|---|
| Production start | `storage.py preflight --project <root>` (also step 4 of `session.py startup`, without the duplicate scan) |
| Between steps of a long render, export or copy | `storage.py watch --project <root>` |
| Before importing a large package or batch | `storage.py gate --job import --target <root> --need-gb N` (the importers gate themselves) |
| Before any render or export | `storage.py estimate --project <root> --minutes M --res WxH [--prores hq]`; the exporters gate themselves |
| After export and QA | post-export housekeeping (below), then `relocate-plan` |
| Weekly, or when the tier drops | `inventory`, `relocate-plan`, `plan --older-than-days 14`, `hygiene` |
| After a production closeout, at the end of an engineering session, and weekly | `splice.py housekeeping` (read-only; `references/housekeeping.md`) |
| At handoff | `storage.py status`; record the tier in `editing/state.md` |

## Retention classes

`storage.py audit` puts every file into one class.

| Class | Examples | Deletable by housekeeping? |
|---|---|---|
| permanent-source | `01 - Footage`, `02 - Photography`, `03 - Music` (any `NN - Footage/Photo/Music/Audio/Source` folder) | never |
| project-dependency | `.prproj` files, Premiere auto-saves, any file referenced by a `.prproj` (read from the gzip XML) | never |
| final-deliverable | everything in `exports/` | never |
| creative-version | studies, previews, screening media, docs, analysis JSON, QA reports | never by housekeeping; only on the director's explicit request |
| recoverable-intermediate | pre-normalisation `*_premiere_master*`, unreferenced package media (rebuildable by its build script) | only masters whose export is verified identical |
| temporary-render | `reference*.mp4/mov` proof renders | yes, once older than the newest final export |
| cache | frames, contact sheets, proof folders, swift and browser caches, harness scratch for this project | yes. In-project caches are trimmed oldest-first to a 200 MB budget; temp-root caches can be cleared completely. |
| failed-artifact | `superseded/` (defective or replaced exports) | yes when a newer final export of the same film exists. Otherwise keep at most the newest 2 per film. |

`00 - Source/` (acquired and recovered sources for remasters, see `youtube-remastering.md`) is a permanent-source folder by this rule. Analysis proxies in `FILM_EDITOR_HOME/archives/youtube/*/proxies/` are caches you can delete; acquired sources are not.

Temp roots are `/private/tmp/<project-slug>-*` and anything listed in `<project>/.film-editor/storage.json` as `extra_roots`, plus `--extra PATH`, typically the harness scratchpad for this project.

## Post-export housekeeping (after export plus QA)

1. Export QA passes (`verify_export.py`).
2. `storage.py plan --project <root> [--extra <scratchpad>]` writes `.film-editor/housekeeping-plan-YYYYMMDD.json`. Each pre-normalisation master is listed only if `verify-export` shows that its export exists, decodes fully with no errors, has a video stream whose packet md5 is identical to the master's, has audio, and matches the master's duration within ±0.1 s.
3. Present the plan once, consolidated by class with sizes, and apply it after the director's go-ahead: `storage.py apply --plan FILE --yes`. Once the director has approved this routine for a project, later post-export plans containing only masters, temporary renders, caches and failed artifacts can be applied as routine; say so in the report.
4. `apply` re-checks every entry: it still exists, is not a symlink, has the same size, sits inside an allowed root, is still unreferenced by every `.prproj`, is not in a protected class or a source or exports folder, and hasn't been modified in the last hour. It logs each action to `.film-editor/housekeeping.jsonl`.
5. Keep useful QA evidence: the `*.qa.md` and `.qa.json` reports, verify reports, and small contact sheets within the 200 MB QA budget.

The plan never contains anything referenced by a `.prproj`, anything in source or exports folders, anything outside the project and its temp roots, harness task or transcript files, or files modified in the last hour (they may be in use, for example by a running agent).

Superseded versions (old exports, build folders, renders of rejected cuts) and the final closeout are not
housekeeping: they go through `scripts/cleanup.py` with the director's approval (`references/cleanup.md`), which
also answers "what is taking up space?" per production (`cleanup.py space`).

## Avoiding accumulation

- **One full-resolution copy per film version.** Normalise loudness with a remux into the final file, then delete the Premiere master once verified. Better still, export the master to a temporary path inside `.film-editor/tmp/` and remove it in the same step.
- **Review and analysis** use lightweight proxies: 540-wide reference renders and downscaled frames.
- **Estimate first:** run `estimate` before batch renders or plate builds. Plates use ProRes 422 or a high-quality H.264 intermediate unless alpha is needed.
- **Supersede, don't stack:** a defective export goes to `.film-editor/qa/full-films/superseded/` and is cleaned once its replacement is verified.
- **Bounded retention:** superseded exports at most 2 per film; QA frames and sheets under 200 MB per project; connector checkpoint sequences are capped by the connector at 10 per sequence; Premiere auto-saves are capped by Premiere (set to 20 versions).

## Premiere caches

- **Media cache:** recommend the director turns on Preferences > Media Cache > "Automatically delete cache files older than 30 days" (or "if cache exceeds" a cap such as 20 GB). Change application settings only with the director's permission.
- **Previews and auto-saves** live next to the project. Auto-saves are bounded by `BE.Prefs.AutoSave.MaxProjectVersions`; video previews can be deleted from Premiere (Sequence > Delete Render Files) when space is critical.
- **Never** delete the Media Cache database or preview files while Premiere is open.
- **If Premiere quits:** look for real evidence before blaming disk space: `~/Library/Logs/DiagnosticReports`, `~/Library/Logs/Adobe/Adobe Premiere Pro <ver>/`, and the Sentry minidumps under `~/Library/Caches/Adobe/Premiere Pro/<ver>/SentryIO-db`.

## External archive storage

Use `references/film-vault.md` for persistent external-vault identity, copy-first archive/restore and unified
browsing. `scripts/vault.py status` checks the configured mount, UUID and marker before vault access. Check storage
on the destination volume; never substitute an internal folder when the drive disconnects. Vault commands retain
local sources. Removing completed local copies requires a verified report and explicit director approval; this is
separate from routine cache housekeeping. Film Vault is archival storage, not an independent backup. Report logical
bytes and allocated estimates separately: APFS shared extents make exact physical recovery unknowable beforehand.


## Automatic version retention, cache watch and external-first roots

- **One retention engine.** `storage_plan.py` (`retention_report`, `make_plan`, `apply_hold`, `restore_held`, `purge`, `retention_kept`) decides everything that is kept or released; `retention.py` is only its command line and `splice.py status` reads the same report. Kept, never released: what cleanup protects (film-level `approved`/`final`/`keep` in versions.json, lifecycle deliverables, `exports/delivery.json`, hard-linked files, Premiere references of this and other productions, inputs of retained versions), plus the current and rollback versions. `validate --version v04 --master FILE` (or `validate-tree --master FILE` for an exported sequence and everything it nests) records the master's SHA-256 (after an ffprobe check) in `.film-editor/versions.json`; a master is evidence only while it exists and still matches, otherwise that version stays kept as `unverified`. Roles: current (newest verified), rollback (the `keep_rollback` before it; none when versions.json sets `"retention": {"rollback": "project-backup"}`, where the verified pre-retention project copy is the rollback and `native_retention.py` keeps one version per edition), approved, unverified, in-flight (newer than current), superseded. Only the derived files of superseded versions (cleanup's categories: exports, builds, renders) can be candidates; music, photos, graphics sources, `.prproj`, originals and camera files never are. Paths are compared case- and NFC-folded on realpaths (`cleanup.keys_of`). Also protected: files changed in the last 15 minutes, symlinks, files inside a git working tree, and anything while another session's lease is held or unreadable (`session.lease_state`: only mine, free or stale pass) or the project's volume is unusable.
- **Workflow.** `plan` writes `.film-editor/retention-plans/<id>.json` and prints the id; `hold --plan ID --yes` re-derives the candidates and moves that plan's files into the one reversible store, `.film-editor/retention-hold` (`storage_plan.hold`, manifest-backed; `restore` puts them back and refuses entries outside the production). cleanup.py's quarantine belongs to its approval-token flow and is recovered with `cleanup.py recover`; retention never writes there. `purge --plan ID --archive-root DIR --yes` deletes only that plan's held files whose copy under DIR is a regular file reached through no symlink, on another device, outside the production, and identical by SHA-256 to the held file; it first re-hashes the current and rollback masters and checks the current delivery package and saved Premiere dependencies. An unreadable delivery package, an unreadable or linked Premiere project, or a missing main project blocks purge. Files named by a saved project, a kept version or the delivery package stay recoverable in the hold store. With `"retention": {"auto": "hold"}` in versions.json, `validate` plans and holds in the same step; nothing is ever deleted automatically. The native checkpoints (`native_build.py` after a saved, read-back build; `native_finish.py` after a review export that passed QA) call the same engine through `retention.checkpoint` after the native sequence step (`references/premiere.md`, Native sequence retention): native checkpoints report in all modes pending disposable acceptance. Explicit applies are bounded to 100 files and reversible with `restore`. A native failure or refusal skips the file step. `gate` exits 2 while candidates remain. For a native sequence step (#67): `storage_plan.retention_kept(production)` returns `{film: {kept: [n], superseded: [n], roles: {n: role}}}`; remove a sequence only when its version is in `superseded` **for the film the sequence belongs to** (roles are keyed per film; a version the delivery package names is kept; `*` is the unnamed film). What is kept is computed over every film, and `--film` only chooses which film's superseded versions a plan may release. With no Premiere project in the production, nothing is released (references unknown).
- **`cache_watch.py`** measures free space and the application caches (Premiere media cache and peak files, After Effects disk cache, Photoshop temp) read-only; `gate` exits 8 (paused) below the free-space floor or above a cache's stop size. Clearing a cache is the application's own action, taken by the designated operator.
- **External first.** `production_roots.py default` no longer chooses an internal root when an external active root is configured but unusable (disconnected, wrong UUID, below its floor); it raises with the reason. An internal root opts in with `"allow_fallback": true`, a decision recorded in the configuration.
