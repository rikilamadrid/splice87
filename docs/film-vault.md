# Film Vault: archive, restore and browse

Film Vault gives your completed productions a permanent external home. It preserves footage, editable projects,
creative assets, final films and production records, then verifies the copy before any local cleanup decision.
It does not open Premiere, edit timelines or upload your library, and it removes local files only through the
separate, token-confirmed reclamation step described below.

## Requirements and installation

Install or update SPLICE87 using the [quick start](../README.md#install-and-start). Vault scripts use Python 3.11+
and the standard library. Volume identity requires `diskutil` on macOS or `findmnt` with a reported UUID on Linux.
Takeout technical inspection, thumbnails and optional browser previews need `ffprobe` / `ffmpeg`. Premiere and its
connector are needed only when reopening and editing a restored production.

Prefer a vault drive with hard links: **APFS** or Mac OS Extended (HFS+) on macOS, ext4 or similar on Linux.
Archive, register and relink publish every file through `scripts/exclusive_publish.py`: a verified file appears under
its final name only when complete, and never replaces an existing one. On exFAT, which has neither hard links nor an
exclusive rename, that publication falls back to a locked, checked rename. It cannot exclude a program outside
SPLICE87 that creates the same name at the same instant, so exFAT vaults are offline-tested only (`experimental`).

Commands below run from the installed skill directory. Paths are examples; substitute your own mounted drive and
project folders. Registration never creates a missing mount path.

```sh
python3 scripts/vault.py register "/Volumes/Archive Drive"
python3 scripts/vault.py status
```

Private configuration defaults to `~/.splice87/vault.json` (or `FILM_EDITOR_HOME/vault.json`). Each command accepts
`--config FILE`. The real mounted volume UUID and `.film-editor-vault.json` marker must match. A disconnected or
swapped drive fails closed, even when another folder has the same name. Do not work around that failure by creating
the missing drive directory on internal storage.

## Archive a completed production

```sh
python3 scripts/vault.py dependencies "/path/Completed Film" --output "/path/reports/dependencies.json"
python3 scripts/vault.py archive "/path/Completed Film" --destination "01 - Film Library/Travel/Completed Film"
python3 scripts/vault.py verify "01 - Film Library/Travel/Completed Film"
```

The destination contains `manifest.json` and `data/`, where the project's relative tree is preserved. The manifest
records the copy's files, sizes, SHA-256 checksums and verification state. Identical existing content can be resumed;
conflicting files are refused. Choose a new destination name for a changed production rather than overwriting an
archived version. Sources remain where they were.

Safe internal relative symlinks can be preserved without following them. An external harness skill link should be
excluded explicitly with `--exclude .claude/skills/splice87`; the exclusion is recorded. Never apply a blanket
exclusion to original footage, unique stems, graphics, editable covers, rights records or project dependencies.

The dependency command reads Premiere gzip/XML paths offline. Already removed media in historical sequences can
appear missing even when approved finals retain their media. Report those findings separately where evidence
permits. Neither this path scan nor matching checksums proves Premiere can reopen the project with all fonts,
plugins, dynamic links and timelines intact. Actual reopening is a separate supervised check.

If a separate finished-film collection already matches archived exports by SHA-256, keep a named path/checksum
index instead of copying the same bytes again. Preserve distinct versions, rights evidence and editable thumbnail
sources even when their names resemble one another.

## Archive the final products (default)

For a finished film the default archive keeps only what you publish and the records that prove it: the final
YouTube and Instagram films, the approved thumbnail and cover, any extras you approved in the delivery package, and
the credits, rights and licences. One folder per film, nothing nested:

```
Films/My Film/
  My Film YT.mp4
  My Film Reel.mp4
  Recommended Thumbnail.jpg
  Recommended Cover.jpg
  .provenance/manifest.json      checksums, roles, approval
  .provenance/records/...        credits, rights, licences, publication texts, QA
```

```sh
python3 scripts/cleanup.py archive-products --project "/path/My Film" --vault            # dry run: the layout
python3 scripts/cleanup.py archive-products --project "/path/My Film" --vault --apply    # copy and verify
python3 scripts/cleanup.py archive-products --project "/path/My Film" --to "/path/Finished Films" --apply   # no vault
```

Files are copied first and verified by SHA-256; nothing in the production is moved. The local closeout that
follows (`cleanup.py closeout`, profile `final-products`) removes the editable Premiere project only after a second,
explicit confirmation, because that ends re-editing; footage and photos stay unless a verified copy exists in a
full vault envelope or on another drive (`cleanup.py record-copy`). A copy in Apple Photos alone is not enough.
To keep the editable project, use the full envelope below (`vault.py archive`) and the `final-cut` closeout.

Your existing archives stay as they are. To see how one would look in the new layout, without changing anything:
`python3 scripts/cleanup.py migration-proposal --archive "01 - Film Library/Travel/Completed Film"`.

## Restore for another cut

```sh
python3 scripts/vault.py restore "01 - Film Library/Travel/Completed Film" --destination "/path/Working Copy"
```

Restore verifies the vault copy and the new working copy, retains the vault archive and refuses conflicting local
files. It does not rewrite `.prproj` files. If Premiere retains old absolute media paths, rewrite them in a new copy:

```sh
python3 scripts/vault.py relink "/path/Working Copy/Film.prproj" --from "/old/project/root" --to "/path/Working Copy" \
  --output "/path/Working Copy/Film relinked v01.prproj" --report "/path/reports/relink.json"
```

`relink` never edits a project in place and refuses projects inside the vault. It reports every rewritten, unmatched,
relative and still-missing reference. It is an offline XML rewrite, not a Premiere reopening test. Otherwise use a documented old-root
to new-root mapping and relink in a versioned working project through the supported connector or Premiere UI.
Keep archived originals unchanged. A restored byte-identical project is not a claimed live reopening test.

## Browse the library

```sh
python3 scripts/vault_catalogue.py
python3 scripts/vault_catalogue.py --query "coast" --json
```

The query searches recorded asset paths, including prior footage; it is a filename/path search, not semantic scene recognition.

The local portal is written to `04 - Catalogue/index.html` inside the configured vault. It connects archived
productions, available final films and historical YouTube records. The existing project catalogue remains useful
for its thumbnails, local previews, metadata, status, filters and editorial recommendations. Keep runtime links
relative to their current project or vault root. Preserve historical absolute paths as provenance rather than
silently rewriting old evidence. Browser playback still depends on codecs; labelled H.264/AAC navigation proxies
can be created with `scripts/archive_previews.py` without modifying original media.

## Incremental Google Takeout

Tell the agent the expected part count. While downloads continue, scan filenames and stat observations without
processing partial transfers:

```sh
python3 scripts/takeout_batch.py scan "/path/Inbox/YouTube Takeout" --project "/path/YouTube Library" --expected-parts 26
python3 scripts/takeout_batch.py scan "/path/Inbox/YouTube Takeout" --source "/path/Previous ZIPs" --project "/path/YouTube Library" --expected-parts 26
python3 scripts/takeout_batch.py import "/path/Inbox/YouTube Takeout" --source "/path/Previous ZIPs" --project "/path/YouTube Library" --expected-parts 26
```

Two unchanged observations at least 60 seconds apart and subsequent ZIP integrity checks are required before import. If any stable part fails its integrity check, that import run imports nothing; replace or remove the damaged part and rerun. Browser partials such as
`.crdownload` and `.part` are excluded; a final-looking filename alone is insufficient. Changed files are deferred.
Original ZIPs stay in place. Metadata can arrive in a later part and is reconciled with the unified film library;
unknown or conflicting fields remain explicit. Expected-part accounting stays incomplete until every expected
part is imported. These are on-demand commands, not a daemon or a download manager.

`--vault-envelope "01 - Film Library/YouTube Archive"` (instead of `--project`) imports beside the immutable `data/` of a
verified vault envelope, holding the vault lock and failing closed if the drive is disconnected. A metadata-only part
that arrives later reconciles films imported from earlier parts by sidecar name, filename, video ID or title; conflicting
values are recorded in `metadata_conflicts` and never overwrite. Identical media in different parts is one film plus a
duplicate record. `.film-editor/archive/takeout-tracker.json` keeps a per-part state (missing, settling, stable,
blocked, imported) across runs and counts browser partials by name only. An interrupted import resumes by rerunning it.

## Local cleanup and storage accounting

The agent first reports verified destinations, source/destination counts, byte sizes, checksums, dependencies,
exclusions and recoverability limits. Only then may you approve removal of specific local completed-production
copies. Archive, verify and restore never delete. Reclamation is two explicit steps:

```sh
python3 scripts/vault.py reclaim-plan "/path/Completed Film" --archive "01 - Film Library/Travel/Completed Film" --output "/path/reports/reclaim-plan.json"
python3 scripts/vault.py reclaim-apply "/path/reports/reclaim-plan.json" --confirm TOKEN
```

The plan is read-only. It lists only files whose size and SHA-256 match both the verified manifest and the vault copy,
excludes everything changed, unarchived or symlinked and AppleDouble `._*` files, totals logical bytes (hard-linked
files are counted but free nothing until every link goes) and prints a confirmation token. By default it also excludes
`.prproj` files, Premiere auto-saves and any media referenced by a `.prproj` under the source; `--project-root DIR`
adds other productions to that reference scan, which covers only the roots listed. References match regardless of
letter case and Unicode normalization, so a path stored differently on a case-insensitive volume still protects its file. `--include-project-media` lists
project files and referenced media too. `--only FOLDER` limits the plan.

`reclaim-apply` needs the token. The token is an HMAC of the whole plan with a secret stored in your private
`FILM_EDITOR_HOME/reclaim-keys/`, so any edit to the plan, by a person or a tool without that folder, is refused; it
is not a signature against someone who can read your home folder. For each file it checks the plan's stat, re-hashes
the vault copy, then re-hashes the local file and re-checks its stat immediately before the move, and skips the file on
any difference. Files go to the Trash of the source's own volume (`~/.Trash`, or `/Volumes/NAME/.Trashes/<uid>` on
external drives) inside `Film Vault reclaim TOKEN/`; `--trash-dir DIR` chooses another folder on that volume. A file on
a different device (a nested mount) is skipped and reported. `--permanent` deletes instead and is only for an explicit
request. Files in the Trash free no space until the Trash is emptied. Every action is journalled; `vault.py ops` lists
unfinished operations.
Active productions, original Takeout ZIPs and irreplaceable
assets are not routine cleanup candidates.

Logical bytes are exact for the listed files. Physical APFS recovery is not: clones, shared extents, hard links,
compression and snapshots can change the result. Record allocated-byte estimates separately and measure actual
free-space change after any approved cleanup. Never claim a sum of logical sizes as guaranteed reclaimed space.

**Archival storage is not an independent backup.** If the vault is the only remaining copy, a drive failure can lose
the archive. Record whether an independent backup exists. A directory named “Archive Backups” on the same volume
does not provide independent protection.

## Natural-language examples

- “Archive this completed film to Film Vault.”
- “Restore this archived travel film so I can create another cut.”
- “Show me all my travel films.”
- “Import the latest YouTube Takeout batch.”
- “Find footage from previous productions.”
- “Reclaim local space from completed films; show the verified cleanup proposal first.”

The agent keeps the archive and restore actions separate from creative approval and publishing. It should preserve
a local resume document with manifest locations, volume identity, verification evidence and remaining parts so
another harness can continue without repeating checks.

## Verification limits and privacy

Synthetic tests cover filesystem safety, copy/verify/restore and failure paths; production-specific manifests hold
real migration results. Report completed checks separately from unperformed Premiere reopening or browser tests.
No claim is made that an offline dependency scan resolves external media automatically. Review external dependencies
and consolidate needed files explicitly before accepting a production as recoverable.

Media, manifests, UUID configuration, thumbnails, logs and generated catalogues remain outside the public skill
repository. A catalogue contains personal metadata and may expose local media; keep it local unless you deliberately
choose to share it. General cloud-agent privacy still applies to anything an agent reads; see [Privacy](privacy.md).
