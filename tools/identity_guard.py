#!/usr/bin/env python3
"""Publication guard: refuse commits whose author or committer email is not an approved public identity.

SPLICE87 is a personal, public project: commits carry only the owner's GitHub noreply address (plus GitHub's own
bot and web-merge addresses). Corporate and personal mailbox addresses are never published.

  identity_guard.py [RANGE]          check commits in RANGE (default: origin/main..HEAD); exit 1 on any violation
  identity_guard.py --pre-push       git pre-push hook mode (reads "<local ref> <sha> <remote ref> <sha>" lines)
  identity_guard.py --audit [REF]    report every identity in REF's history (default: --remotes); never fails

Install the hook once per clone (worktrees share it):  ln -sf ../../tools/identity_guard.py .git/hooks/pre-push
Allowed identities: tools/identity_guard.py ALLOWED / ALLOWED_SUFFIX (edit only on the owner's word).
Published exceptions: PUBLISHED_EXCEPTIONS names single commits, by full sha and role, that are ALREADY public on main
and cannot be rewritten without the owner's authorisation. An exception never covers another commit, another role, or
a new commit with the same address; it only lets branches that contain main be pushed again.
"""
import subprocess, sys
from pathlib import Path

OWNER_NOREPLY = "6415272+rikilamadrid@users.noreply.github.com"
ALLOWED = {OWNER_NOREPLY,
           "noreply@github.com"}                              # GitHub web merges and squash commits
ALLOWED_SUFFIX = ("[bot]@users.noreply.github.com",)          # dependabot and other GitHub apps
# Exact full sha -> roles exempted. Add only on the owner's word, only for a commit already published on main.
PUBLISHED_EXCEPTIONS = {
    # 2026-12-05: PR #71 merged with the GitHub web button, which recorded the account's personal address as author
    # (committer is GitHub). Already public on main; the owner authorised a single-commit exception, no rewrite.
    "cab5eb196112c9be4086a5dbdd7ec5fe90702eaf": ("author",),
    # Owner-authorized author-only exceptions for the already-public merges of PRs #105 and #106.
    "3470010a010c4b3fc171110e167af24507354acc": ("author",),
    "0c9589ff11acc6ce53e6764ec0699c21047bdc53": ("author",),
    # 2026-12-10, owner-authorised (no rewrite): PR #108 merged via `gh pr merge`, personal address recorded as author.
    "349c0b31789ce9c7730086ef8d05f6d4fedc362d": ("author",),
    # 2026-12-10, owner-authorised (no rewrite): PR #109 rebase-merged on GitHub, personal address recorded as
    # committer of each rebased commit. Integration now fast-forwards main with release.py promote instead.
    "b6e88a2ab1ea84f22964c1fca63da97f77836013": ("committer",),
    "c9f85bc29e93a899e45e1fd3a9274d495d46cb0e": ("committer",),
    "c6f28e08ac0b7e59ea2a4c97ccb2425a73947b16": ("committer",),
    "35d991197f391e643e5b466849bfcea64a556d83": ("committer",),
    "8402a0c3bf15bd7ac75dc681fa1199217d47dc31": ("committer",),
    "610c237780daccb01a81b63e85baf5b5a663f8cc": ("committer",),
    "f6d88f75115e6353ef63fcd5c0ccda825c794cdd": ("committer",),
    "d538bb1ec0f8687380e9574ef8d94dd9de0bc639": ("committer",),
    "9632d72a05b19f979f7b2238d6794ae7d8639aa8": ("committer",),
    # 2026-12-20, owner-authorised (no rewrite): GitHub merges of PR #146 (2026-12-18) and PR #148 (`gh pr merge`,
    # 2026-12-20) recorded the personal address as author; committer is GitHub, signature verified. Author only.
    "aa264019356b677fb652720e6c368eb72c21c3a0": ("author",),
    "13b4b5a32fe9648597a6c60f507309985699d0fc": ("author",),
}
ZERO = "0" * 40


def git(*args, repo=None):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def allowed(email):
    e = email.strip().lower()
    return e in ALLOWED or e.endswith(ALLOWED_SUFFIX)


def bad_roles(sha, author, committer, exceptions=None, *, owner_only=False):
    """Roles of one commit whose address is not allowed, minus an exact published exception for that sha."""
    exempt = (PUBLISHED_EXCEPTIONS if exceptions is None else exceptions).get(sha.strip().lower(), ())
    approved = (lambda email: email.strip().lower() == OWNER_NOREPLY) if owner_only else allowed
    return [f"{role} {e}" for role, e in (("author", author), ("committer", committer))
            if not approved(e) and role not in exempt]


def violations(*revs, repo=None, exceptions=None, owner_only=False):
    out = []
    for line in git("log", "--format=%H%x09%ae%x09%ce", *revs, repo=repo).splitlines():
        sha, author, committer = line.split("\t")
        bad = bad_roles(sha, author, committer, exceptions, owner_only=owner_only)
        if bad:
            roles = ", ".join(item.split(maxsplit=1)[0] for item in bad)
            out.append(f"{sha[:10]}: unapproved {roles} identity")
    return out


def report(bad, what):
    if not bad:
        return 0
    print(f"identity_guard: {len(bad)} commit(s) in {what} carry an unapproved email (only the owner's GitHub "
          "noreply may be published). Fix before pushing, e.g. set `git config user.email <noreply>` and "
          "`git rebase <base> --exec 'git commit --amend --no-edit --reset-author'`:", file=sys.stderr)
    for b in bad:
        print("  " + b, file=sys.stderr)
    return 1


def main(argv):
    if argv and argv[0] == "--audit":
        ref = argv[1:] or ["--remotes"]
        counts = {}
        for e in git("log", "--format=%ae%n%ce", *ref).split():
            counts[e] = counts.get(e, 0) + 1
        for e, n in sorted(counts.items(), key=lambda x: -x[1]):
            print(f"{n:6d}  ok  {e}" if allowed(e) else f"{n:6d}  unapproved identity [redacted]")
        return 0
    if argv and argv[0] == "--pre-push":
        bad = []
        for line in sys.stdin.read().splitlines():
            parts = line.split()
            if len(parts) != 4 or parts[1] == ZERO:
                continue                                   # deleting a remote ref publishes nothing
            local, remote = parts[1], parts[3]
            revs = [f"{remote}..{local}"] if remote != ZERO else [local, "--not", "--remotes"]
            bad += violations(*revs)
        return report(bad, "the push")
    rng = argv[0] if argv else "origin/main..HEAD"
    return report(violations(rng), rng)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
