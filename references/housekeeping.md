# Studio housekeeping

`scripts/housekeeping.py` (also `splice.py housekeeping`) looks across every production. It joins the existing tools;
each kind of clutter keeps its one owner:

| Clutter | Owner |
|---|---|
| Superseded versions, closeout, reclaiming an archived film | `cleanup.py` (`cleanup.md`) |
| Superseded exports held aside | `retention.py` |
| Caches, stale agent scratch, browser clones | `storage.py plan`, `storage.py hygiene` (`storage.md`) |
| Finished engineering worktrees | `tools/worktrees.py retire` |
| Expired renderer binaries, orphaned disposable scratch jobs | `studio_reclaim.py` (preview; `--apply`) |
| Recent-file lists, loose folders outside productions | `housekeeping.py` |

## Checkpoints

Run `splice.py housekeeping` (read-only, a few seconds, no drive is walked):

1. **After a production closeout**, once `cleanup.py verify` passes.
2. **At the end of an engineering session**, with `housekeeping.py audit --checkout <repository>`: retire what the
   worktree line reports as `RETIREABLE` and is yours.
3. **Weekly**, with the storage checks.

Report what it finds in two or three lines. Do not turn it into a campaign while a production is working.

## Naming Adobe projects

A recent-file list shows only the file name, so ten projects called `scene.aep` cannot be told apart.

- Name a new project for its production, version and shot: `<Production> <Version> <Shot>.aep`. This applies to
  production-specific generators too.
- **Never rename an existing generated project to tidy a list.** Generators, render records and seals refer to it by
  name and hash; `composition.aep` from the After Effects recipes and any project named in a `*-render.json`, `transport.json` or
  sidecar are examples. A rename breaks the seal check of finished movies. Change the name in the generator, for the
  next version, and let the old version leave through `cleanup.py`.
- Ask the session that owns a production before proposing any change inside it.

## Recent files

`housekeeping.py recents` previews; `--apply` drops entries whose file is gone. `--generic` also drops names that say
nothing. Only the preferences file changes, never a project. After Effects and Premiere rewrite the list when they quit,
so `--apply` refuses while the application runs; never quit an application the director or another session is using. The
previous file stays next to it as `*.bak-recents-<time>`; to undo, close the application and copy it back. An entry on a
drive that is not mounted is kept. A file written in a form the tool does not know is refused whole. Tested on synthetic
preferences; not yet confirmed in a relaunched application, so check the list after the first use. For Illustrator, Photoshop and Media Encoder use the application's own command
(*File > Open Recent > Clear*, where it exists): their lists are not in a documented text format.

## Quarantine

`housekeeping.py quarantine PATH ... --reason TEXT` previews, `--apply` moves to `SPLICE87 Quarantine/<time>/` on the
same external volume (or the data home for the internal disk), with a `manifest.json` written before anything moves.
`housekeeping.py restore MANIFEST --apply` puts everything back and skips an item when something else is at its place. It works from wherever the folder is now; the audit
stops listing a set whose drive or folder was renamed. It refuses anything inside a
production or a git checkout, open files, and anything changed in the last 24 hours. Nothing here deletes: the space
returns only when the director approves emptying a quarantine folder.
