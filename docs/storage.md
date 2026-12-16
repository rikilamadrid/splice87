# Storage planning

Short films were using far more internal disk than their length suggests. This page records where the space goes, what changed and what is not yet done.

## Where the space goes (one 1080p30 documentary, measured)

| Category | Size | Cause |
|---|---|---|
| Graphics | 5.6 GB | Every animated card is a ProRes 4444 render with alpha: about 43 MB/s (688 MB for 15.9 s), so a 16 s card is about 690 MB |
| Superseded exports | 4.0 GB | Every earlier version is kept in full |
| Source | 1.8 GB | Original media (kept) |
| Current exports | 1.1 GB | The deliverables (kept) |

Adobe's own caches were small here (about 1.7 GB), so the cache was not the main cost. The large items are the intermediates SPLICE87 renders itself, plus kept versions. Adobe's published guidance is to put media cache and scratch on a fast drive separate from the system disk, to edit with proxies and to keep the system volume from filling. That guidance was not re-read for this change; check it against the current Adobe help pages before relying on it.

## What changed

- `scripts/storage_plan.py` estimates a job (`estimate`), reports bytes per category (`report`), and makes a read-only retention plan (`retention`; use `--report` to see retained files and the reasons). `verify_export.py --edition-format FORMAT --edition-version N` records the edition and export hash. Retention keeps the latest validated edition and one rollback in each format, and protects approved exports, delivery assets, dependencies and unknown files. Edition-QA candidates are limited to `exports/superseded`; versions.json `validated` records add the derived files of superseded versions. `retention.py` is the command line over this one engine (plan id, hold, restore, purge, gate); see `references/storage.md`.
- A job that declares its workload is gated by a requirement sized to that job: 20 GiB of OS headroom plus 1.25 times the estimated output and scratch. The 60 GiB floor still applies to every job that declares no workload.
- Volumes for production files, scratch and media cache are read from `$SPLICE87_HOME/storage.json` or `SPLICE87_PRODUCTION`, `SPLICE87_SCRATCH`, `SPLICE87_MEDIA_CACHE`. That file is personal and never belongs in the repository.
- `spec_key`, `reuse` and `clone` give a render a content address (spec bytes plus kit version), find an existing render with that address, and copy it as an APFS clone that costs no extra space.

## One system per concern

Three storage tools had grown in parallel. They are now divided by job, and none duplicates another:

| Concern | Tool |
|---|---|
| Volume tiers, gates, production roots, estimates, inventory, duplicates, stale-scratch hygiene, verified relocation | `scripts/storage.py` and `scripts/production_migrate.py` (`references/storage.md`) |
| Budgeted, self-deleting job scratch folders | `scripts/scratch.py` |
| Adobe workload estimates and the workload-sized gate, reversible hold and restore, content-addressed reuse | `scripts/storage_plan.py` |
| Shared space reservations, graphics-version retention plan | `scripts/resource_ledger.py` |

Root cause of the large temporary files: every session wrote wherever was convenient, with no budget and no record of what had been promised, so nothing stopped two jobs claiming the same free space and nobody could say whose files were disposable.

- `scratch.job_dir` claims its budget in the shared reservation ledger before it creates anything and releases it on exit. A claim that would leave less than the 20 GiB headroom after every other live claim is refused. Claims of dead processes expire.
- `resource_ledger.py graphics PRODUCTION` plans older versions of the same graphic (`name_v01`, `name_v02`) beyond the newest, minus every version an editable project references (Premiere by exact path, After Effects and Photoshop files by name). It is a plan; nothing moves. On the On the Road production it found 63 older versions all referenced by editable projects and only 0.99 GiB releasable, so retiring versions does not fix that production's 13 GB of graphics. The saving there has to come from rendering less.
- Stale scratch from other sessions is handled only by `storage.py hygiene`, which acts on age and open files, never on a running session's folder.

## Where these tools are actually invoked

Checked by searching the scripts, not assumed:

| Tool | Called by | Enforced? |
|---|---|---|
| `storage.py` gate | `native_build`, `native_finish`, `remaster`, `plan_preview`, `motion_kit`, `takeout_*`, `yt_acquire`, `geodata`, `scratch.job_dir`, `heavy_queue` (jobs that declare `project`, `need_gb` or `target`) | Yes: the script refuses at a restricted tier, unless the director's explicit `--storage-override` is given or the production carries an owner-authorised override record (`storage.py authorise-override`); neither goes below the 30 GiB OS floor |
| `storage.py preflight`, scratch summary | `session.py startup` and `status` | Informational: reported, never blocks |
| `storage_plan` workload requirement | `adobe_common.run_script` (After Effects and Photoshop scripts) and the After Effects render | Yes. The Media Encoder adapter, delivery journal and demo still use the older flat 60 GiB check (`storage_check`) |
| `resource_ledger.claim` | `motion_kit` render (reserves the render's estimated space, with margin, while it runs) and `scratch.job_dir`; claims are per disk (device), not per folder | Yes for those two |
| `scratch.py` job folders | agents that follow `references/orchestration.md` and `references/sound-mixing.md` | **No**: a documented rule, not enforced by any script. `session.py status` shows what is large |
| `plan_preview` | gate and owned scratch reservation | Scratch is checked between stages. `per_device_io_jobs` limits concurrent opted-in I/O jobs on the same filesystem device. |
| `native_finish`, `remaster` exports | gate | Native finish registers each received round with its byte count and hash. Full edition validation still uses `verify_export.py`. |

## Measured: a cheaper codec is not a free saving

A 4 s sample of an opaque-looking full-frame plate (ProRes 4444, 12-bit 4:4:4 with alpha) was re-encoded as ProRes 422 HQ: 173 MB became 116 MB (33 % smaller), but the result differs from the original by only 36.9 dB PSNR, and 4:2:2 subsampling softens coloured type edges. That is not a no-loss change, so SPLICE87 keeps 4444 for graphics and does not switch codec automatically. Real savings have to come from rendering fewer and shorter intermediates, reusing renders by content address, and holding superseded versions.

## Measured: lightweight Adobe jobs on a 43 GiB-free system volume

| Job | Old rule | New requirement |
|---|---|---|
| Photoshop cover or After Effects project build | refused (60 GiB) | allowed (needs 21.9 GiB) |
| 16 s After Effects alpha card | refused (60 GiB) | allowed (needs 21.0 GiB) |

## Not done

- Nothing yet chooses a cheaper codec automatically: opaque cards could be ProRes 422 HQ and still images need no movie. The rates for those codecs are in the table but only the 4444 figure was measured here.
- Lightweight script jobs (After Effects project builds, Photoshop covers) and the After Effects render declare their workload, so they need about 22 GiB free instead of 60. Other callers and the content-addressed cache are not wired yet.
- Agents are not forced to use `scratch.job_dir`: only jobs that call it are budgeted and reserved. Scratch written some other way stays invisible until `storage.py hygiene` or `scratch.py report` sees it.
- No external SSD was available to test, so the configured-volume path is unit-tested only.
- Proxy workflows for Premiere are not implemented.
