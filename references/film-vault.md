# Film Vault workflows

Use this reference for external-vault registration, completed-production archiving, restoration, prior-footage
search, unified browsing, incremental Takeout and local-space requests. The end-user commands and limitations are
in `docs/film-vault.md`. Run scripts relative to the installed skill directory.

## Establish identity and scope

1. Read project state and the configured vault (`FILM_EDITOR_HOME/vault.json`, normally `~/.splice87/vault.json`).
2. `scripts/vault.py status` must establish the mounted volume UUID and vault marker. Registration is an explicit
   setup action on an existing mount. If the drive is absent, swapped, locked or unidentifiable, stop vault I/O;
   never `mkdir` a substitute mount directory. macOS uses `diskutil`; Linux uses `findmnt`.
3. Inventory only productions in scope. Keep active productions and ongoing downloads untouched. Check free space
   on the destination volume for the complete copy and transfer staging. A disconnected drive is not empty storage.

## A renamed vault volume

The vault is found by its **volume UUID**, never by its name. If the registered root is missing but the same UUID is
mounted elsewhere (the volume was renamed, so `/Volumes/Old Name` became `/Volumes/New Name`), `vault.py` uses the new
mount point after the usual UUID and marker checks, and `storage.py preflight` and `session.py startup` say so:
"volume … is mounted at …, but vault.json names … (renamed?)". Relocation symlinks, the storage policy and the vault's
own records still name the old path until you run:

```sh
python3 scripts/vault.py relink-mount --from "/Volumes/Old Name" --to "/Volumes/New Name"           # dry run
python3 scripts/vault.py relink-mount --from "/Volumes/Old Name" --to "/Volumes/New Name" --apply
```

It rewrites `vault.json`, `storage-policy.json`, `productions.json` and any `--json FILE`, the vault's
`manifest.json` and `lifecycle.json` files (never anything under an envelope's `data/`), and the symlinks under the
policy's `production_roots` (or `--scan DIR`). It refuses unless the new path is the registered volume (UUID and
marker) and the old path is gone, and refuses to retarget a link whose new target is missing. Each change is
logged to `FILM_EDITOR_HOME/vault-relink-mount.jsonl`, and local configs are backed up as
`<file>.pre-relink-mount.<time>`. It is idempotent: a second run finds nothing left to do. `.prproj` files are not
touched; use `relink` on a copy.

## Copy, verify, retain

- Inventory the entire project: camera originals, `.prproj` and backups, generated graphics/stems, music and rights,
  final cuts/covers, editable sources, editing records and state. Do not omit a dependency because it is generated.
- `scripts/vault.py dependencies SOURCE --output NEW_JSON` is a read-only gzip/XML path report. It does not prove
  final-sequence closure, plugin/font availability, dynamic links, relinking or actual Premiere reopening. Where
  final sequences can be traced offline, record the method and uncertainty separately. Document pre-existing gaps.
- Reconcile separate deliverables by size and SHA-256. Preserve distinct cuts and titles; matched filenames alone
  are not deduplication evidence. A checksum-to-archived-path index can consolidate identical deliveries without
  writing a second full copy.
- `archive SOURCE --destination RELATIVE` writes `RELATIVE/manifest.json` plus `RELATIVE/data/`. Existing identical
  files support resume; conflicting content is refused. Keep exclusions explicit and recorded (`--exclude RELATIVE`),
  never silently drop media. Preserve safe internal relative links without following them; exclude external harness
  links explicitly rather than archiving another skill or an unrelated production.
- Run `verify RELATIVE`. Independently compare source and destination counts, sizes, SHA-256 and dependency findings.
  Preserve source state, historical paths and all originals. Archive, verify and restore never remove local files;
  only `reclaim-apply`, after the director approves a plan, moves verified identical files to the Trash.

## Final products archive (the default for an approved film)

The default archive of an approved, completed production holds **final products only**: the final YouTube and
Instagram exports (and master), the approved thumbnail and cover, explicitly approved extras, and the provenance
and licensing records. `scripts/cleanup.py archive-products --project ROOT --vault` (or `--to DIR` without a vault)
writes one canonical folder `<Collection>/<Film>/` (collection default `Films`): the films and covers at the top,
a hidden `.provenance/` sidecar with `manifest.json` (sizes, SHA-256, roles, sources, approval facts) and
`records/` (credits, rights, licences, publication texts, QA, the delivery package). No `data/` wrapper, no
editable project, no history; identical deliverables are stored once. It is copy-first and checksum-verified
through the vault's own copy routine, under the vault lock and identity checks; `vault.py` refuses to nest an
envelope inside such a folder. A full envelope (`archive`, below) is the optional choice when the director wants
the editable project and originals archived too, and it is what lets originals be removed locally.

Existing envelopes are never restructured. `cleanup.py migration-proposal --archive REL` reads one (manifest and
archived delivery package only, no lock, no journal) and prints the proposed final-products layout; adopting it is
a new `archive-products`, keeping the envelope.

## Restore and relink

`restore RELATIVE --destination LOCAL` verifies the archive and restored copy. Choose a separate working directory;
conflicting files are not overwritten. Retain the vault copy. The relative project tree supports relinking, but
Premiere may retain old absolute paths. Use `vault.py relink` (below) to write a new versioned copy with the
source root rewritten to the restored root, and read its rewritten/unmatched/missing report. That is an offline XML
rewrite. Then open the new copy in Premiere after project identity, lease and checkpoint gates and confirm media is
online before editing; relink any remaining items there. Never modify an archived `.prproj` or point `--to` at vault data.

## Unified library and Takeout

`scripts/vault_catalogue.py` creates the local vault portal; project-local archive catalogues retain their media,
metadata, thumbnails, previews and editorial notes. Use `vault_catalogue.py --query WORD --json` to search indexed asset paths, not inferred scene content. Keep original-to-edition IDs and production status. Runtime
links should be relative to their current project or vault root; historical absolute probe paths remain provenance.

`scripts/takeout_batch.py scan INBOX --project ROOT --expected-parts N` records stable observations at least 60 seconds apart. Additional
`--source DIR` inputs can include previously imported ZIPs. Do not read, move or rename `.crdownload`, `.part` or
other browser partials. A `.zip` extension alone does not establish completion. Import only stable completed ZIPs
that pass integrity inspection; compare source stat before/after processing. Reconcile metadata across completed
parts, retain ambiguous findings, and keep the library incomplete until all expected numbered parts are imported.
No scheduler or background download monitor is implied; rerun on demand.

A part that holds one oversize file can arrive as a **bare media file** instead of a ZIP. It is identified by its
download URL's `i=` index (part = i + 1; macOS keeps the URL in the file's where-from metadata, or pass
`--bare-part FILE=N`), imported byte for byte as that part, and never reported as missing. `takeout_batch.py tidy
INBOX` reports browser leftovers with their proof: a `name (1).zip` copy equal to `name.zip` by full SHA-256, and a
`.crdownload`/`.part` partial that is a byte prefix of its completed file; `--apply` removes only proven leftovers
that no process holds open. Never extract Takeout onto the internal SSD while a vault is registered (the storage
gate refuses it; see `storage.md`).

## Relink, reclaim, journal

- After `restore`, `relink COPY.prproj --from OLD --to NEW --output NEW_COPY.prproj` writes a new project with rewritten
  absolute path prefixes and reports unmatched references. Call it an offline rewrite; reopening in Premiere is separate.
- `reclaim-plan SOURCE --archive REL --output PLAN.json` is the default path: present its candidates, exclusions,
  logical bytes, hard-linked items and APFS caveat. It excludes `.prproj` files, auto-saves and media referenced by
  `.prproj` files under SOURCE; add `--project-root DIR` for every other production that might reuse this footage
  (the scan covers only those roots). `--include-project-media` lifts the exclusion; ask first. Run
  `reclaim-apply PLAN.json --confirm TOKEN` only after the director approves that plan. It reads the `.prproj`
  references under the plan's scan roots again (a project saved or created after the plan refuses the whole plan; a
  file referenced now is skipped), re-verifies each file and moves it to the source volume's Trash (`--trash-dir` to
  choose one); use `--permanent` only on explicit request.
- One closeout reads the archive once. `archive`, `reclaim-plan` and `lifecycle.py set local-cleanup|archived` share the
  archive's journal of digests: a file is read again only if its size, dates or inode changed since it was hashed, and always on exFAT, FAT and network volumes, which cannot show that
  (`lifecycle.py ... --full-rehash` reads everything). `reclaim-apply` still re-reads every file it moves.
- Links to installed skills (`.claude/skills/...`) inside a project are not part of the film: they are recorded and not
  followed.
- Run `vault.py ops` at session start to find interrupted or failed vault operations; rerun the recorded command to resume.
- For Takeout in a vault envelope use `takeout_batch.py ... --vault-envelope REL`; the part tracker lives in the envelope.

## Cleanup gate and handoff

Present exact candidate paths, file counts, logical bytes, verified destination and excluded/missing dependencies.
State that APFS clones, hard links, compression and snapshots make immediate physical recovery uncertain; measure
free space after any approved removal rather than promising the sum of file sizes. Ask for explicit local-removal
approval only after verification. Do not remove ZIPs, vault originals, irreplaceable assets or active productions.

Film Vault is archival storage, not an independent backup. After local removal it may be the only copy; record that
fact and the independent-backup status without claiming redundancy. Persist configuration, manifests, checksum
ledgers, dependencies, consolidation maps, catalogue location, current blockers and the next command in the local
resume document. Public commits contain only generalized tools/docs and synthetic test fixtures.


## Portable productions, reliable relinking and fallbacks (`scripts/portability.py`)

- `audit --project ROOT` lists what each main Premiere project references: inside the production, outside it, missing, or bound to a `/Volumes/...` path. A production is portable only when nothing is outside it or missing.
- `manifest --project ROOT` records the relative path, size and SHA-256 of every referenced file inside the production (`.film-editor/portable-manifest.json`).
- `relink-plan --project ROOT --new-root DIR [--old-root DIR]` finds where each missing reference now lives: by its path relative to the old root, else by name, then verified against the manifest: the size and, when recorded, the SHA-256 must agree (a size-only match is reported as unverified by hash). Only unique matches count; a filename alone never relinks. An ambiguous or absent file is listed, never guessed. A single old-to-new prefix is applied with `vault.py relink` on a copy; run `relink-plan` again afterwards (zero missing means the paths resolve; it is not a Premiere reopening test).
- `capabilities` says which stages can run on this machine now (plan QA, facts, delivery gate, preflight, FFmpeg preview, export verification) and what each unavailable stage needs, with its independent fallback. The live Premiere edit has none: hold the plan, the journal and the preview, and resume when the connector returns.
