# Contributing to SPLICE87

Thanks for helping. The most useful contributions come from real editing: something you tried on a real film, what happened, and what you would tell the next editor.

## What helps most

- **Creative techniques.** Add to `references/` with its purpose, when *not* to use it, and how to do it with the tools here (native Premiere, FCP XML, rendered, or unavailable). Restraint is part of the technique.
- **Premiere recipes.** A sequence of connector calls you verified, with the Premiere version and the failure it avoids. Update `references/capability-matrix.md` with honest status: demonstrated, verified or unverified.
- **Bug fixes** in `scripts/`, with a test that fails before the fix.
- **QA checks** that caught a real problem in an export.
- **Media-source adapters** (photo libraries, cloud storage, other cameras) and **editing integrations** (other NLEs through their own connectors). Each must be optional, detect its dependency, and degrade gracefully.
- **Documentation** that a first-time user found missing.
- **Reproducible examples** built on synthetic or openly licensed media, never personal footage.

## Ground rules

- Keep the director in charge: the skill proposes and explains, the user decides.
- No capability claims without verification. Unverified means unverified, in the docs and in the matrix.
- A new backend, bundled asset (font, image, sound, data) or third-party tool needs its entry in `LICENSES/registry.json` in the same change; `python3 tests/test_licences.py` fails without it. Record `unverified` rather than guessing a licence.
- Scripts use the Python standard library (3.11+), ffmpeg/ffprobe, or Swift on macOS. Ask in an issue before proposing a new dependency.
- Never commit media, project files, frames, transcripts, personal names or machine paths. The publication scan in `tests/test_skill.py` and gitleaks in CI catch the obvious cases; you are responsible for the rest. Keep your own private terms (names, titles, volume names) in `~/.splice87/private-denylist.txt` (shape: `assets/templates/private-denylist.example.txt`), and the scan refuses them locally. Never commit that file.
- Keep `SKILL.md` short. Detail belongs in `references/` (for the agent) or `docs/` (for people).

## Development

```sh
git clone https://github.com/rikilamadrid/splice87.git && cd splice87
./install.sh                     # optional: use your clone as your installed skill
python3 tests/test_skill.py      # structure, spec, installer, adapters, publication scan
python3 tests/test_smoke.py      # synthetic media end to end (needs ffmpeg)
python3 tests/test_audio.py      # audio scripts (needs ffmpeg)
python3 tests/test_production.py # plan builder, render match, reframing, events, subject QA, VLM client (needs ffmpeg)
python3 tests/test_session.py    # session leases; run it from inside a Claude Code or Codex session
python3 tests/test_photos.py     # Apple Photos import with a mocked osxphotos
python3 tests/test_media_intelligence.py  # catalogue, fake PhotoKit fetch, triage, transcription, sheets
python3 tests/test_photo_ingest.py   # photo ingest, EXIF, contact sheets (needs ffmpeg)
python3 tests/test_motion_render.py  # geo layer and title regression (macOS with swift; skips elsewhere)
python3 tests/test_worktrees.py      # worktree lifecycle tool on throwaway repositories
```

CI also runs the official [`skills-ref`](https://github.com/agentskills/agentskills/tree/main/skills-ref) validator. To run it locally, install it into a virtual environment from that repository and run `skills-ref validate <path to a folder named splice87>`.

Changes that touch Premiere behaviour should be exercised in a **disposable sandbox project**, never a real one, and the pull request should say which Premiere version and which tools were used.

## Operating policy (integration and release)

- **One integration and release owner.** Exactly one harness owns `main`, release branches, tags, releases and the global install at a time; the director names it. Everyone else hands work over as a branch with a note on its pull request (or in a shared coordination log, if the maintainers keep one).
- **No competing release branches and no unauthorised pushes to `main`.** A release uses a single linear integration branch. Use `python3 tools/release.py promote vX.Y.Z --pr N --head HEAD_SHA --base MAIN_SHA` to verify exact PR checks and both commit identity roles, then fast-forward `main`. This preserves the reviewed commits and avoids a server-generated merge identity. CI rechecks every push to `main`. A published exception requires the owner's express approval and names only its exact commit and role in `PUBLISHED_EXCEPTIONS`.
- **No accumulation of open PRs.** Open a PR only for work that will be reviewed and merged in the same sitting; if five are open, stop and consolidate before opening a sixth. A freeze on new PRs is declared in the coordination log.
- **Delivered means installed.** A feature is delivered only after implementation, independent review (by a reviewer that did not write it), merge, release and installation. A PR is not delivery.
- **Capability labels stay honest.** Passing CI does not make a capability `verified`: that label needs native evidence (see `docs/adobe-validation.md`). Offline-tested work is `experimental`.
- **Worktrees live under the managed root.** Create engineering worktrees with `python3 tools/worktrees.py allocate NAME` (under `<repo-parent>/<repo-name>-worktrees/`, or `$SPLICE87_WORKTREE_ROOT`), never in `/tmp`, `/private/tmp` or `$TMPDIR`. Pathfinder ticket worktrees keep their own claims and are left to Pathfinder. Git's worktree metadata is the only registry.
- **A task closes with its worktree.** An engineering task is closed only when its worktree is retired with `python3 tools/worktrees.py retire PATH --apply` (dry run first; it removes only clean worktrees whose commits are on a remote branch, patch-equivalent in `origin/main`, or in a verified `--bundle`, and never deletes branches) or explicitly handed over to a named owner in the hand-off note. `python3 tools/worktrees.py list` exits 3 when worktrees exceed `$SPLICE87_WORKTREE_BUDGET` (default 20) or any sits in a temporary directory; a hand-off is not complete while it does. `prune` forgets registrations whose directory is already gone.
- **Every engineering agent owns the whole lifecycle.** Implement → test → independent review → merge → close the issue with evidence → release → deploy the runtime → retire the worktree. An open PR, an implemented but unclosed issue, an unreleased merge or a finished but unretired worktree is unfinished work, not a handoff. Close an issue only on real evidence; never fabricate acceptance. Do not split work you can finish into new issues. Escalate to the director only credentials, spending, irreversible data loss, significant licensing decisions and subjective creative acceptance.
- **Never merge on GitHub.** The merge, squash and rebase buttons (and `gh pr merge`) record the account's personal address as author or committer, which fails `tools/identity_guard.py` on `main`. Integrate only by fast-forwarding `main` to the reviewed head with `tools/release.py promote`.
- **Production comes first.** Creative productions take precedence over discretionary engineering. Engineering never holds Premiere, After Effects, Photoshop, Kdenlive, render capacity or storage bandwidth that a production needs. It takes leases through `session.py`, releases them at every checkpoint, and stops at the next safe point when a production needs the resource.
- **Bounded engineering.** At most two engineering agents run at once, and at most one of them drives a native application. A failing step is retried at most twice before it is recorded and escalated. A native acceptance session runs at most two hours before a checkpoint, and every subprocess has a timeout. An improvement found during production is fixed proportionately: the defect in hand, with its test. It does not open an unbounded campaign.
- **One system per concern.** Before adding a mechanism, search for the existing one (for example storage: `docs/storage.md`) and extend it.

## Pull requests

- One topic per pull request, with a short description of what changed and how it was verified.
- Update `CHANGELOG.md` under *Unreleased*.
- If a capability moved from a private production, say so and confirm that private material was removed.

## Releases

Semantic versioning: PATCH for fixes, documentation and maintenance; MINOR for new backward-compatible capabilities and integrations; MAJOR for breaking changes, with migration notes. Published tags and releases are never moved or rewritten. The version lives in two places, `SKILL.md` (`metadata.version`) and the top released entry of `CHANGELOG.md`; a test keeps them in step. Each release is a tag on a revision that passed CI. Publication runs through `tools/release.py check|publish vX.Y.Z --pr N`, which the `release` workflow calls by itself once `validate` passes on the `main` push of a promoted release (run it by hand only if that workflow is unavailable; never watch CI from an agent session): it refuses unless the PR is merged, CI is green on the merge commit, and that commit carries the version, changelog section and release notes; each step runs alone and is confirmed before the next.
