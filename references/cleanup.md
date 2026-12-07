# Cleanup: versions and closeout

`scripts/cleanup.py` removes superseded work safely: **Inventory → Plan → Approve → Apply → Verify → Recover**.
It never deletes: files are moved to the volume's Trash (or a quarantine folder on the same volume) and can be put
back. It is built on `storage.py` (policy), `vault.py` (Premiere reference scan, keyed tokens, the Trash),
`lifecycle.py` (states, protected productions, sequence graph) and `session.py` (leases). Housekeeping of caches
alone stays with `storage.py plan/apply` (`references/storage.md`); removal of local copies after a verified vault
archive stays with `vault.py reclaim-plan/reclaim-apply` (`references/lifecycle.md`).

## When the director says…

| Words | Command |
|---|---|
| "what is taking up space?", "how big is this project?" | `cleanup.py space --project <root>` (read-only; alias `inventory`) |
| "v04 is approved", "approve v04, keep v02", "clean up the old versions" | `cleanup.py approve-version --project <root> --version v04 [--keep v02] [--film "LIS YT"] --by "<director>"` |
| "the film is final, close it out", "final cleanup", "archive this production" | `cleanup.py archive-products --project <root> (--to DIR \| --vault)` then `cleanup.py closeout --project <root>` (default profile `final-products`) |
| "keep the Premiere project, I may re-edit it" | `cleanup.py closeout --project <root> --profile final-cut` |
| "keep everything editable, just clear caches" | `cleanup.py closeout --project <root> --profile full` |
| "keep only what plays" (older wording, originals always kept) | `cleanup.py closeout --project <root> --profile playback` |
| "archive it and free the space" (in Local cleanup, after the final-products archive) | `cleanup.py reclaim --project <root>` (the recorded archive, or `--products-archive REL` / `--products-folder DIR`), then apply, verify and `lifecycle.py set archived` |
| "go ahead" (after reading the summary) | `cleanup.py apply --project <root> --plan ID --confirm TOKEN [--exclude PATH ...]` |
| "yes, I won't re-edit it" (only after the summary said it ends re-editing) | add `--remove-editable-project` to that apply |
| "I have another copy of the footage on drive X" | `cleanup.py record-copy --project <root> --path REL --copy /Volumes/X/...` |
| "how would my old archives look in the new layout?" | `cleanup.py migration-proposal --archive VAULT_RELATIVE` (or `--envelope DIR`), read-only |
| "did it work?", "how much did we free?" | `cleanup.py verify --project <root> --plan ID` |
| "bring back X", "undo the cleanup" | `cleanup.py recover --project <root> --plan ID [--path REL ...]` |
| "what cleanups are there?" | `cleanup.py list --project <root>` (or `status --plan ID`) |

Present the plan's `summary.md` (grouped by category with counts and sizes, never thousands of names) and wait for
an explicit go-ahead. To cancel, do nothing: an unapplied plan changes nothing. `--exclude` may only keep more;
it matches case-insensitively, and an exclude that matches no candidate refuses the whole apply (a typo never
lets a file go).

## What a plan contains

`<root>/.film-editor/cleanup/<plan_id>/plan.json` and `summary.md`: the approved version, kept versions, profile,
every candidate with its category, reason, size, inode, timestamps and SHA-256, a summary of what is protected and
why, unknown files, Premiere actions, reusable contributions, vault status, a logical size and an honest recoverable
estimate (hard-linked files excluded; APFS clones and snapshots may keep blocks; the Trash frees nothing until it is
emptied), the recovery location, blockers and uncertainties. The token is an HMAC with a per-plan key in
`FILM_EDITOR_HOME/cleanup-keys/`; an edited plan is refused. Planning writes nothing else.

## Classification

Every file is one of: **protected-original** (source folders, camera originals, `.zip` and other archives,
photographs without derivation metadata), **required-final-dependency**, **approved-deliverable** (the delivery
package, publication assets, QA records), **retained-record**, **reusable-contribution**, **redundant**, or
**unknown** (kept). A file is redundant only when all three hold:

1. it is of a derived, regenerable kind (renders, exports, build outputs, caches);
2. metadata attributes it to a version that is not retained: build plans (`*.plan.json`: the outputs they declare,
   `outputs`/`produced`/`renders`/`stills`, and edit_build's same-name `.xml`/`.edl.md`/`.native.json`; anything
   else a plan names is an input, and a folder's name counts for nothing),
   graphics specs (`package.json`, `*.spec.json`), export sidecars (`<file>.json`, `<stem>.qa.json`), or
   `.film-editor/versions.json` artifacts. A name token such as `_v03` alone never counts; a name that contradicts
   its metadata makes the file unknown. Skill caches (`.film-editor/tmp`, `frames`, `previews`, …) and Premiere
   render previews are the only exception;
3. nothing retained references it: no `.prproj` of this production or of any other production under the storage
   policy's `production_roots` (`--also-scan DIR` adds more), no retained build plan or graphics spec, not the
   delivery package, no symlink inside the production.

Version cleanup supersedes only versions **older** than the approved one; newer work in progress is kept.

**Apple Photos evidence.** Inventory and plans annotate protected originals that `photos_verify.py verify` found
byte-identical in Apple Photos (`photos_evidence`, valid while the file's size and modification time are unchanged)
and count them in the summary. It is evidence only, `photos-verified`, never an independent backup: it does not
change any classification and never makes an original removable alone (see `final-products` below).

## Profiles

| Profile | Removes | Keeps |
|---|---|---|
| version cleanup (`approve-version`) | superseded exports, build folders and timeline XML, experiment renders, graphics renders, audio intermediates, photo compositions of older versions; caches | everything else; the lifecycle state does not change; the approval is recorded in `.film-editor/versions.json` |
| `full` | verified caches and temporary previews only | the editable project, deliverables, sources, history, creative assets |
| `final-products` (default) | version cleanup plus discovery, caches, the editable `.prproj` and every auto-save, the outputs the approved version's build plans and graphics specs declare, thumbnail/cover options, Adobe editable sources and their intermediate inputs, and originals **only** when their preservation elsewhere is verified (below) | the final films (platform exports, master), the approved thumbnail and cover, approved extras, provenance and licensing records, metadata, originals without verified preservation, unknown files |
| `final-cut` (optional: keeps editability) | the above plus discovery analysis, scratch renders, older auto-saves (newest kept) | final videos, covers, publication assets, the project and every file its retained sequences use, originals, metadata, QA, credits |
| `playback` (exceptional) | also the editable `.prproj`, its auto-saves, and the outputs the approved version's build plans and graphics specs declare (never what they use as inputs; media without derivation metadata is an original) | playback deliverables, covers, publication docs, originals (never removed) |

Choosing a profile is not permission to lose editability. Whenever a `final-products` plan removes editable project
material (the `.prproj`, auto-saves, build plans, graphics and editable sources, intermediates needed to re-edit),
and always for `playback`, the summary says in bold "this ends timeline re-editing", and apply needs the second,
separate flag `--remove-editable-project`; without it apply is refused and nothing moves. Say it plainly to the
director and wait for that second yes.

A `final-products` closeout needs the delivery package (`exports/delivery.json`): what it names as final is what
stays. Final films are `exports[].file` and `master`; covers are `youtube_thumbnail.file` and `reel_cover.file`
(options and `sources` are working material); `extras` lists additional approved deliverables; `metadata`,
`rights`, `licenses`, `credits`, the QA records and files under `rights/`, `licenses/`, `credits/`, `provenance/`
… are provenance. Without a package the plan is blocked. Editable sources inside a folder named `source` (or any
source folder) stay: they are treated as originals.

**Originals (footage, photos, ZIPs, audio sources).** Only `final-products` may propose one, and only when its
preservation elsewhere is verified now: (1) a copy in the production's recorded, verified vault envelope (same
path or same content; every envelope file is re-hashed at plan and again at apply, a mismatch refuses the whole
apply), or (2) a recorded `second-independent-copy` (`cleanup.py record-copy`: on another volume, outside the
production, not a hard link; the copy is re-hashed at plan and at apply). `photos-verified` evidence (Apple Photos,
same account) is shown and counted but never enough alone: those originals stay. An original another production or
a symlink still uses stays. Unknown files always stay.

**Adobe-generated assets.** An asset made by After Effects, Photoshop, … carries `<output>.splice87.json`
(`{"kind": "splice87/derived-asset", "version": "v04", "app": …, "editable_sources": [rel], "inputs": [rel],
"outputs": [rel], "generator": …}`, paths relative to the production root). Its version attributes the outputs
(which follow their deliverable like any render). A sidecar never reclassifies an original: the original checks run
first, and only a recognised editable format (`.aep`, `.psd`, `.ai`, `.mogrt`, …) named in `editable_sources` of a
sidecar whose output exists, or an input that metadata itself attributes as a derived output, is editable
material: kept by version cleanup, `full` and `final-cut`, removable by `final-products` and `playback` only with
`--remove-editable-project`. Anything else a sidecar names keeps its own classification (media without derivation
metadata stays an original).

Closeout needs the production **Approved** (or in Local cleanup); a production with no lifecycle record is Active
and is refused. Protected productions are always refused.

**Premiere sequences are never removed offline.** The plan lists `premiere_actions` (sequences of superseded versions).
Run `cleanup.py checkpoint --project <root> --plan ID` (copies the `.prproj` into the plan folder), remove the
sequences through the Premiere connector, save, then make a new plan: files used only by those sequences become
candidates then. Without the connector, report the blocker; the files stay, because apply never moves anything the
project still references.

**Reusable contributions.** Before a `final-products`, `final-cut` or `playback` closeout discards experiments, text specs and notes
(motion specs, art direction, technique notes, graphics specs) are copied, with private paths replaced, to
`FILM_EDITOR_HOME/contributions/<production>/` with an `index.json`. Media is never copied there.

## The final-products archive

`cleanup.py archive-products --project <root> --to DIR` (a local folder the director names; no vault needed) or
`--vault` (the configured Film Vault, identity-checked and locked) creates one canonical folder per film:

```
<Collection>/<Film>/
  <final films>.mp4, <approved covers>.jpg, <approved extras>
  .provenance/manifest.json            files, sizes, SHA-256, roles, sources, approval facts (no history)
  .provenance/records/<production path> credits, rights and licences, publication texts, QA, delivery package
```

No `data/` wrapper, no editable project, no production history; byte-identical deliverables (a master equal to the
YouTube export) are stored once, the manifest listing every role. Without `--apply` it reports the layout only.
With it, every file is copied first into a staging file, hashed, published with an exclusive link (nothing is ever
replaced; a conflicting file refuses), the folder re-verified against the manifest (nothing unrecorded, no symlink)
and the manifest marked verified; rerunning resumes. The production is never changed except for the record
`.film-editor/final-products.json`, which the closeout summary reports. `vault.py` keeps reading existing envelopes
unchanged. `cleanup.py migration-proposal --archive VAULT_RELATIVE` (or `--envelope DIR`) reads an existing
envelope's manifest and archived delivery package and prints how it would map to this layout, what it would collapse
and what would stay behind (editable project, originals, history). It writes nothing and restructures nothing:
adopting the layout means a new `archive-products` from the production or a restored copy, keeping the envelope.

**Reclaim (free the space).** Once the production is in Local cleanup against a final-products archive
(`references/lifecycle.md`), `cleanup.py reclaim` plans the removal of every local file that archive covers:
files byte-identical to it, originals whose preservation is verified (vault envelope or recorded second independent
copy, never Apple Photos alone; an original matched only in a same-volume `--to` folder does not count), and
exactly the files the applied closeout listed and moved, should identical bytes be back. Nothing another production
uses (its projects are scanned again at plan and at apply), nothing created since, no unknown file, nothing under
`.film-editor/` (state, records, cleanup journals for `recover`) and no exception-kept file is proposed. It is an ordinary plan: same key and token,
summary, Trash or quarantine, journal, `verify` (which re-verifies the archive and reports what remains) and
`recover`. At apply the archive's manifest must be unchanged (same SHA-256), no candidate reached through a new
symlink, every file still covered the same way, and each
archived copy is re-hashed right before its local file moves: a damaged copy keeps that file (journalled
`refused`, status "applied, some files kept") while the rest go. Then `lifecycle.py set archived` passes.

## Apply safeguards (fail closed)

Before anything moves: the token; leases (a project or Premiere lease held by another live session refuses; at
closeout this session's leases are released first, `session.py release_before_cleanup`); the production's
`.prproj` files, build plans and delivery package unchanged since the plan, and no project of another production
new or changed (otherwise the whole plan is stale); a **fresh** classification that still finds every candidate
redundant (references read again now); every candidate's size, timestamps, inode and device as planned, a path
inside the production with no symlink component; no candidate open in another program; and, when the plan relied
on a verified vault archive, the archive re-verified. With no vault configured the vault is skipped. Each file is
re-hashed right before it moves; a mismatch stops the run. Moves are same-volume renames into
`SPLICE 87 cleanup <plan_id>` in the Trash, `--quarantine DIR` (same volume, outside every production), or
`.film-editor/quarantine/<plan_id>/` when there is no Trash; parked files are never scanned again. `.film-editor/retention/` (native sequence retention's journal and its pre-retention project copies, `references/premiere.md`) is a protected record: its project copies are not auto-saves to age out and never candidates; only `native_retention.py prune` deletes them. The bucket is
bound to the plan's key when apply starts, and `recover` trusts only journal entries parked inside it; nothing
is ever emptied or deleted. Every move is journalled in the plan folder: an interrupted apply resumes where it
stopped, and applying a completed plan again reports `already-done`.

## Verify and recover

`verify` checks the retained deliverables (SHA-256, and decoding with `ffprobe` when available), that each
retained project still parses and every media file its retained sequences use resolves, and the vault archive if
used. It writes `recovery.json` (original path, parked path, SHA-256) and reports the measured free-space change
(statvfs, across the apply runs) apart from the logical bytes still parked. `recover` moves files back, refusing a
destination that exists again and checking the SHA-256.
