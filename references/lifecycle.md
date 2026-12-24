# Production lifecycle

Every production moves through one permanent lifecycle. The production root (for example the folder that holds
every production, listed in the storage policy's `production_roots` or as an active root in `storage-roots.json`, `references/storage.md`) holds **working productions only**; the Film
Vault holds the **authoritative archival copies**. `scripts/lifecycle.py` records the state and refuses a step whose
conditions are not met.

| State | Meaning | Enter with |
|---|---|---|
| **Active** | the production exists (the default when nothing is recorded) | — |
| **Editing** | cutting is under way | `set editing` |
| **Review** | a cut is with the director | `set review` |
| **Approved** | the director approved the deliverables | `set approved --approved-by NAME --deliverable "SEQ" ...` |
| **Local cleanup** | the vault copy is verified; local copies may now be removed | `set local-cleanup --archive VAULT_RELATIVE` |
| **Archived** | cleanup done (or an explicit exception recorded); the vault copy is authoritative | `set archived` |

Allowed moves: Active → Editing → Review → Approved → Local cleanup → Archived, plus Review → Editing (notes),
Approved → Editing (reopen the cut; `--note` required), Local cleanup → Approved (abandon the cleanup; nothing is
restored) and Archived → Active (restored for a new cut with `vault.py restore`; `--note` required). Anything else is
refused with the allowed next states. Every move records who (`--by`), when, and the evidence.

The director's rule is that a production cannot be marked Archived until its complete external project is verified
and unnecessary local copies have been removed. So the local cleanup is the step recorded **before** the Archived
mark: Local cleanup authorises the removal, Archived records that it is done.

## Four separate facts at approval

Approval and archival rest on four facts that are recorded separately and never merged into one "pass":

| Fact | Who or what establishes it | Blocks approval and archival? |
|---|---|---|
| **Technical validation** | `verify_export.py` QA records, delivery assets, safe areas, editable project (`delivery.py check`) | Always |
| **Factual verification** | `fact_check.py` on the film's claims and its evidence inventory | Yes, unless the director authorised archival (below) |
| **Creative approval** | the director's acceptance of the cut, in their own words | — (required for Approved) |
| **Archival authorization** | the director's word that the approved deliverables may be archived as delivered | — |

**A final approval is asked for once.** Before asking, run `delivery.py check` and tell the director in one message
what the review found and what could not be judged. When they approve, record it:

`delivery.py approve --project ROOT --by NAME --statement "their words" --disclosed "where they were told" [--archive "their words"]`

It binds the approval to the SHA-256 of the master and every export. From then on creative findings on those files
(requirements unmet or not judged, sections the reviewer failed, a review gate that never ran) are
`accepted_exceptions`: closed, named, never counted as passes. It refuses, and writes nothing, while something the
director cannot settle is missing: technical validation, runtime caps, rejected media that cannot be identified in the
plan, damaged ledger entries, a stale review. Facts that failed are never accepted this way: without the archival
authorisation they refuse the approval, with it they stay `open_findings` and are printed. A fault found later, another
fault under the same requirement, an instruction added afterwards or one changed byte of an export opens it again.

**Requirements belong to a film and to a direction.** Several films may share one ledger: `intent.py add --film NAME`
limits an instruction to the films it names. When one film changes direction,
`intent.py redirect --film NAME --basis "their words"` lists what stops applying to that film (dry run; `--apply`
records it); exclusions and runtime caps stay, other films keep everything. Do it when the direction changes, not at
delivery: one closeout was stopped by 28 instructions, most of them written for other episodes or an older cut.
`exports/delivery.json` → `production` is the film's name.

Without `approve`, when the director accepts the cut and authorises its archival while factual or creative findings remain, record both
statements in `exports/delivery.json` → `director_acceptance` (`creative_approval` and `archival_authorization`, each
with `approved_by`, `at` and the director's `statement`, quoted, not paraphrased into a stronger claim). The fact check
must still have been run and the independent review must still exist; their unresolved findings become
`open_findings`, carried in the package, the Approved record and the vault provenance. They are **not** exceptions
and **not** passes: never write per-claim `fact_exceptions` or a creative-review `exception` in the director's name
to make a check pass, and never describe the director's approval as independent verification of the film's facts.
Non-critical creative and factual findings do not block the archival of explicitly approved deliverables; technical
failures and an invalid review record (stale, wrong export, reviewer = author) always do.

Run the definitive frame review and fact check **before** the cut goes to the director for final approval (they
cover the covers and publication text too), so that open findings are a choice the director makes knowingly rather
than something discovered after approval.

## Production closeout (the standard end of every production)

APPROVAL → VERIFIED ARCHIVAL → CREATIVE AND TECHNICAL POSTMORTEM → REUSABLE KNOWLEDGE EXTRACTION → GLOBAL SKILL
INTEGRATION → WORKSPACE CLEANUP → FINAL VERIFICATION → PRODUCTION CLOSED.

1. **Approval**: the four facts above, recorded; `lifecycle.py set approved`.
2. **Verified archival**: `cleanup.py archive-products --vault` (final films, approved covers, provenance), then a
   full decode of every archived video and a SHA-256 match against the production; the editable project as a vault
   envelope (`vault.py archive`, excluding only superseded material that no final depends on).
3. **Postmortem**: independent reviewers per discipline read the actual record (briefs, director notes, reviews,
   QA, fact check) and classify each candidate lesson as validated, failed or unsupported, with evidence.
4. **Knowledge extraction**: only validated lessons, generalised (no names, places, paths or private art), each into
   the existing canonical reference; personal taste into `~/.splice87/creative-profile.md` / `sonic-profile.md`.
5. **Skill integration**: through the repository's governance (branch, tests, the release owner); "delivered means
   installed" applies.
6. **Workspace cleanup**: `cleanup.py closeout` / `reclaim` after the vault copy verifies; Premiere's recent list
   loses the production's projects (back up the preferences first; removing a reference never deletes a file).
7. **Final verification**, then `lifecycle.py set archived`.

## The guards

**Approved** needs `--approved-by` (the director, recorded), at least one deliverable sequence name, and a
verified delivery package: `scripts/delivery.py check` must pass on `exports/delivery.json` (exports, thumbnail and
cover, publication texts, credits and rights, the editable project, QA records; `references/publication.md` §7).
The verified items are recorded as the transition's evidence. The deliverables are what the vault check verifies.

**Local cleanup** and **Archived** both need the vault copy verified. On the registered, mounted, identity-checked
Film Vault (`vault.py`'s UUID and marker check):

1. the archive envelope (`vault.py archive <production> --destination <VAULT_RELATIVE>`) has a valid manifest marked
   verified, and every file in it is re-hashed against the manifest;
2. it holds a Premiere project (`.prproj`), and each deliverable sequence is found in it;
3. every media file those sequences reference (walking the project's object graph from the sequence, so nested
   sequences and subclips count) resolves on the vault with the manifest's size and SHA-256. A reference to the
   original local location resolves to its archived copy in the envelope, or, when that file was relocated
   (`storage.py relocate-apply` left a link), to the link's vault target; a reference to the vault (a relinked
   copy, or media relocated into another envelope) is checked against that envelope's manifest. **Every** path a
   media object records (FilePath and ActualMediaFilePath) must verify; a media object without a usable absolute
   path, or a deliverable sequence with no media at all, refuses. Every sequence carrying a deliverable's name is
   checked. Media outside both the production and the vault refuses: it would not be archived;
4. a full local ↔ vault comparison finds **zero local files without an identical vault copy** (same path or same
   content anywhere in the envelope; links left by `storage.py relocate-apply` count only when their target is a
   vault file recorded in an archive manifest with the same size and SHA-256). Relocation targets are recorded at
   Local cleanup, so Archived can re-verify them after the links are gone. Only the lifecycle state file and
   `.DS_Store` are ignored.

**With a final-products archive** (the default policy) instead of a full envelope, name it on the transition:
`--products-archive VAULT_RELATIVE` (on the Film Vault, after `cleanup.py archive-products --vault`) or
`--products-folder DIR` (the local folder `archive-products --to` wrote). Local cleanup and Archived then:

1. re-verify the archive: its `.provenance/manifest.json` lists exactly the folder's files and every one is
   re-hashed (on the vault through the same UUID, marker and lock checks);
2. require the `cleanup.py closeout` (profile `final-products`) applied completely, with `--remove-editable-project`
   recorded in its journal when the plan removed editable material;
3. require every local file outside `.film-editor/` (the production's own records, which stay with its state) to be
   one of: identical to an archived file (for an **original** only when the archive is an independent copy: on
   the verified vault, or on another volume, outside the production, not a hard link; a same-volume `--to` folder
   covers deliverables only); an original whose preservation elsewhere is verified now (a copy in the
   production's verified vault envelope, or a recorded `second-independent-copy` re-hashed; `photos-verified`
   alone never counts); exactly a file the applied closeout listed and moved (same bytes); or covered by the
   recorded exception. A file another production (or a link) still uses, a file created since, unknown files,
   links and unpreserved originals are not covered: keep them with `lifecycle.py exception` or stay Approved.

The removal itself is `cleanup.py reclaim` (plan, token, apply, verify, recover; `references/cleanup.md`), which
leaves only `.film-editor/` (the state, the production's records and the cleanup journals) and exception-kept
files; those records are kept when Archived is recorded, so `cleanup.py recover` still works until the Trash is
emptied.

The record says which kind was used (`archive_kind`: `envelope` or `final-products`, plus `products_archive` or
`products_folder`), and is kept in the archive's `.provenance/lifecycle.json` (outside the products, so the archive
still verifies) instead of beside an envelope. A recorded envelope (`archive`) stays recorded and is still what
lets originals count as preserved. Everything about envelopes is unchanged.

**Archived** additionally needs the local cleanup completed: no local files remain but the state file, or every
remaining file is covered by an explicit exception:

```sh
python3 scripts/lifecycle.py exception --project "<root>" --reason "upload pending" --approved-by "<director>" --keep exports/
```

Kept files must still be identical on the vault (rule 4). The exception is reported at every startup until the
files go.

Removing superseded versions while the production stays active, and the final closeout after approval
(`final-products` by default; `final-cut`, `full` or `playback`), are `scripts/cleanup.py` (`references/cleanup.md`):
version cleanup leaves the state unchanged, closeout needs Approved or Local cleanup. The default archive of an
approved production is **final products only** (`cleanup.py archive-products`: `<Collection>/<Film>/` with the
films, covers and a hidden `.provenance/` sidecar, copy-first and verified, into the vault or a local folder);
keeping the editable project is the optional `final-cut` profile.

This tool **deletes no media**. The removal itself is `vault.py reclaim-plan` (read-only proposal) and, after the
director approves the plan, `vault.py reclaim-apply` with the printed token (re-verified against the vault, moved to
the Trash). When Archived is recorded, the record is written beside the vault envelope
(`<VAULT_RELATIVE>/lifecycle.json`, outside `data/`, so the envelope's manifest still verifies) and into the machine
index `FILM_EDITOR_HOME/productions.json`; then only the local state file and empty folders are removed, so the
production root no longer lists the production. If cleanup removed the whole folder, the transition reads the
record kept beside the vault envelope.

## Other commands obey the lifecycle

Only a completed, verified, **Approved** production may be archived, relocated or cleaned up:

| Command | Allowed states |
|---|---|
| `vault.py archive` of a production | Approved, Local cleanup, Archived |
| `storage.py relocate-plan` / `relocate-apply` (checked again per file at apply) | Approved, Local cleanup, Archived |
| `vault.py reclaim-plan` / `reclaim-apply` (local copies removed) | Local cleanup |
| `lifecycle.py exception` | Approved, Local cleanup |

Active, Editing and Review productions (and any production with no lifecycle recorded, which is Active) are
refused, and so is every protected production, whatever its state. A path belongs to a production when it lies in
a child of a policy `production_roots` folder, or under the nearest folder (below the home folder) holding a
`.film-editor/` folder, a `CLAUDE.md` or a `.prproj`. When there is no such marker at or above the path, the nearest ancestor with a Premiere project in one of its direct sub-folders (`Prod/Premiere/a.prproj`, `Prod/footage/c.mov`) is the production, so a path inside it cannot slip past the gate; if an ancestor cannot be read, the command is refused. A production root itself, or any folder that holds productions without being inside one,
is refused outright: name one production at a time. Relocation checks each file's own production. Paths that
belong to no production and hold none (a Takeout download, a scratch folder) are not gated; a production folder
that is missing is refused, since its state cannot be read. Closing a project in Premiere, ending a session or exporting never changes the
state: only `lifecycle.py set` does.

## Protected productions

A production named in the storage policy's `protected_productions` is never touched: `set`, `exception`, `verify`
and `show` refuse it, as do the archival, relocation and cleanup commands above, and `status` lists it as protected
without reading inside it. The match is on every component of the path as given and as resolved (so `..`, `.`,
symlink aliases and paths inside the production count), NFC-normalized and case-folded. A production root that is
itself a symlink is refused.

## Commands

```sh
python3 scripts/lifecycle.py status                       # every production in production_roots, plus the index
python3 scripts/lifecycle.py show   --project "<root>"
python3 scripts/lifecycle.py verify --project "<root>" --archive "Productions/My Film"    # the guard, read-only
python3 scripts/lifecycle.py set approved --project "<root>" --by "<agent>" --approved-by "<director>" --deliverable "My Film YT master v03"
python3 scripts/lifecycle.py set local-cleanup --project "<root>" --by "<agent>" --archive "Productions/My Film"
python3 scripts/lifecycle.py set local-cleanup --project "<root>" --by "<agent>" --archive "Productions/My Film" \
    --originals-archive "Productions/My Film — Camera Originals"   # originals kept outside the production
python3 scripts/lifecycle.py set archived --project "<root>" --by "<agent>"
python3 scripts/lifecycle.py set local-cleanup --project "<root>" --by "<agent>" --products-archive "Films/My Film"
python3 scripts/lifecycle.py verify --project "<root>" --products-folder "/path/Finished Films/My Film"   # read-only
python3 scripts/lifecycle.py validate "<root>/.film-editor/lifecycle.json"
```

Exit codes: 0 ok, 2 refused, 1 usage error.

**Originals kept outside the production.** A deliverable may reference camera originals in a shared media folder
(for example `Original Media/Videos/<trip>`), outside both the production and the archive envelope. The guard refuses
such a reference ("outside the production and the vault") until an identical copy is archived: `vault.py archive
<folder> --destination "<…> — Camera Originals"` (only the referenced files, every other entry an explicit
`--exclude`; keep each file's `._` companion on exFAT, which holds its extended attributes), then pass
`--originals-archive` with that envelope. A reference passes only when the local file's size and SHA-256 equal a
file recorded in a verified originals envelope, and that vault file re-hashes to its manifest. The envelopes are
recorded in the lifecycle (`originals_archives`) so `set archived` re-checks them. Nothing outside the production is
ever removed by local cleanup; the originals stay where they are.

AppleDouble companions (`._name.prproj`, macOS metadata on exFAT) are never read as Premiere projects, locally or in
the vault copy.

**Immutable archive, mutable records.** The editable-project envelope is immutable. Closeout itself writes records
afterwards (cleanup plans and journals, hand-offs, versions), so before every `set local-cleanup` and `set archived`
the production's `.film-editor/` (without the state file) is copied to a new, verified envelope
`<archive> — Lifecycle Records/<UTC time>`, recorded in `records_archives`. The guard matches local records against
the latest snapshot, never against the project envelope. `set archived` takes a final snapshot, refuses if a record
changes after it, writes the Archived record beside the envelope, and moves the matched local records to the
production volume's Trash (recoverable). Unchanged files are not re-hashed: pass `--hash-journal` (above).

## Director authorizations

The director answers once; every harness reads the answer from the production's lifecycle record (kept beside the
vault archive too), never from a harness's memory:

```sh
python3 scripts/lifecycle.py authorize --project "<root>" --operation remove-sequences \
    --subject "Film 16x9 v01" --subject "Film 16x9 v02" --approved-by "<director>" --basis "<their words>" --by "<agent>" \
    [--scope "incomplete builds"] [--bind master=/path/to/file]
python3 scripts/lifecycle.py authorizations --project "<root>"      # each with active | consumed | invalidated: why
```

An authorization covers one operation and its exact subjects. `--bind` ties it to files by SHA-256: if one changes,
the operation changed materially and the authorization no longer applies (`invalidated`). Repeating the same
authorization changes nothing while it is active; the same answer after it was used is a new record with its own id.
Operations consume it when done (`lifecycle.py consume --id` for one that does not); Archived consumes the closeout
operations (`archive-records`, `local-reclaim`, `mark-archived`). Once the local folder is gone, `authorize` and
`consume` write the record beside the vault archive. Before asking the director, read
`authorizations`; an active one is the answer. `native_retention.py` honours `remove-sequences` (references/premiere.md).

## At startup and preflight

`storage.py preflight` (step 4 of `session.py startup`) adds a `lifecycle:` note, never a blocker, for every
production in the production roots that is Approved, in Local cleanup, or Archived by exception and still occupies
the production root or internal storage, with its allocated size. Act on it at a safe point: verify the vault copy,
propose the reclaim plan to the director, then record Archived.

## State file

`<production>/.film-editor/lifecycle.json` (schema 1, kind `film-editor/production-lifecycle`): `production`,
`state`, `deliverables`, `archive` (vault-relative), optional `cleanup_exception` (`reason`, `approved_by`, `at`,
`keep`), and `history` (each entry `at`, `from`, `to`, `by`, optional `note`, `approved_by`, `evidence`). The
history must be a chain of allowed moves ending at `state`; an invalid file is refused, never reset.
