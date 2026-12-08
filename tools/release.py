#!/usr/bin/env python3
"""Release gate for SPLICE87 maintainers: a tag is created and published only for a merged, green, verified commit.

  python3 tools/release.py promote v1.13.0 --pr 26 --head SHA --base SHA
                                                                   fast-forwards main to the checked PR head
  python3 tools/release.py check   v1.13.0 --pr 26 [--repo DIR]   read-only: prints every gate and exits 2 on any failure
  python3 tools/release.py publish v1.13.0 --pr 26 [--repo DIR]   runs `check`, then tags, pushes the tag and creates the
                                                                   GitHub release, each step only after the previous one
                                                                   is confirmed

Gates (all must pass; none is skipped):
  1. The PR is MERGED, and its merge commit is on origin/main (fetched now).
  2. Every CI check run on that merge commit has concluded successfully (none pending, none failed).
  3. The merge commit contains the release: SKILL.md `version` equals the tag without "v", CHANGELOG.md has a
     "## X.Y.Z" section, and docs/releases/X.Y.Z.md exists.
  4. The tag does not exist locally or on origin, and no GitHub release with that name exists.
Each command is run on its own and its result is checked before the next; nothing is chained.
Standard library plus git and gh.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path


class Gate(Exception):
    pass


def run(cmd, repo, check=True):
    p = subprocess.run(cmd, cwd=repo, capture_output=True, text=True)
    if check and p.returncode:
        raise Gate(f"{' '.join(cmd)} failed: {(p.stderr or p.stdout).strip()[:300]}")
    return p


def git(repo, *args, check=True):
    return run(["git", *args], repo, check).stdout.strip()


def gh_json(repo, *args):
    return json.loads(run(["gh", *args], repo).stdout or "null")


def version_of(tag):
    m = re.fullmatch(r"v(\d+\.\d+\.\d+)", tag)
    if not m:
        raise Gate(f"tag {tag!r} is not vX.Y.Z")
    return m.group(1)


def file_at(repo, commit, path):
    p = run(["git", "show", f"{commit}:{path}"], repo, check=False)
    return p.stdout if p.returncode == 0 else None


def check_contents(version, skill, changelog, notes_exists):
    """Gate 3 on the given file contents (testable without git)."""
    problems = []
    m = re.search(r'^\s*version:\s*"?([0-9.]+)"?\s*$', skill or "", re.M)
    if not m or m.group(1) != version:
        problems.append(f"SKILL.md version is {m.group(1) if m else 'missing'}, expected {version}")
    if not re.search(rf"^## {re.escape(version)}\b", changelog or "", re.M):
        problems.append(f"CHANGELOG.md has no '## {version}' section")
    if not notes_exists:
        problems.append(f"docs/releases/{version}.md is missing")
    return problems


def check_runs_ok(runs, required=()):
    """Gate 2 on a list of check runs: at least one, all completed, all successful/neutral/skipped."""
    if not runs:
        return ["no CI check runs on the merge commit"]
    bad = [f"{r.get('name')}: {r.get('status')}/{r.get('conclusion')}" for r in runs
           if r.get("status") != "completed" or r.get("conclusion") not in ("success", "neutral", "skipped")]
    finished = {r.get("name") for r in runs if r.get("status") == "completed" and r.get("conclusion") == "success"}
    missing = set(required) - finished
    problems = [f"CI not green: {', '.join(bad)}"] if bad else []
    if missing:
        problems.append("required release checks have not succeeded: " + ", ".join(sorted(missing)))
    return problems


RELEASE_CHECKS = {"macos-render", "skill", "secrets"}


def check_identities(repo, commit_range, *, historical=False):
    import identity_guard
    exceptions = identity_guard.PUBLISHED_EXCEPTIONS if historical else {}
    bad = identity_guard.violations(commit_range, repo=repo, exceptions=exceptions, owner_only=not historical)
    if bad:
        raise Gate("unapproved commit identities: " + "; ".join(bad[:5]))


def check_local_tagger(repo):
    import identity_guard
    ident = git(repo, "var", "GIT_COMMITTER_IDENT")
    email = re.search(r"<([^<>]+)>\s+\d+\s+[+-]\d{4}$", ident)
    if not email or email[1] != identity_guard.OWNER_NOREPLY:
        raise Gate("configure the release checkout with the owner's GitHub noreply tagger identity")


def promote(tag, pr, head, base, repo):
    version = version_of(tag)
    if any(not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha) for sha in (head, base)):
        raise Gate("promotion requires the full reviewed --head and --base commit IDs")
    info = gh_json(repo, "pr", "view", str(pr), "--json", "state,isDraft,headRefOid,baseRefName")
    if (info["state"] != "OPEN" or info["isDraft"] or info["headRefOid"] != head
            or info["baseRefName"] != "main"):
        raise Gate("the open, ready PR must target main at the expected exact head")
    git(repo, "fetch", "--quiet", "origin", "main")
    if git(repo, "rev-parse", "origin/main") != base or git(repo, "rev-parse", "HEAD") != head:
        raise Gate("the local head or reviewed main changed; re-evaluate the release")
    if base == head or run(["git", "merge-base", "--is-ancestor", base, head], repo, check=False).returncode:
        raise Gate("the reviewed head must fast-forward the verified main base")
    check_identities(repo, f"{base}..{head}")
    slug = gh_json(repo, "repo", "view", "--json", "nameWithOwner")["nameWithOwner"]
    runs = gh_json(repo, "api", f"repos/{slug}/commits/{head}/check-runs", "--jq", ".check_runs")
    problems = check_runs_ok(runs, RELEASE_CHECKS)
    problems += check_contents(version, file_at(repo, head, "SKILL.md"), file_at(repo, head, "CHANGELOG.md"),
                               file_at(repo, head, f"docs/releases/{version}.md") is not None)
    if problems:
        raise Gate("; ".join(problems))
    # A regular push refuses to replace a diverging history if main moves after the checks above.
    git(repo, "push", "--quiet", "origin", f"{head}:refs/heads/main")
    if git(repo, "ls-remote", "--heads", "origin", "main").split()[:1] != [head]:
        raise Gate("remote main does not match the reviewed head after promotion")
    print(f"ok  fast-forwarded main to reviewed head {head}")


def check(tag, pr, repo):
    version = version_of(tag)
    out = []
    git(repo, "fetch", "--quiet", "origin", "--tags")
    info = gh_json(repo, "pr", "view", str(pr), "--json", "state,mergeCommit,baseRefName")
    if info.get("state") != "MERGED" or not info.get("mergeCommit"):
        raise Gate(f"PR #{pr} is {info.get('state')}, not MERGED: nothing may be tagged")
    sha = info["mergeCommit"]["oid"]
    if run(["git", "merge-base", "--is-ancestor", sha, "origin/main"], repo, check=False).returncode:
        raise Gate(f"merge commit {sha[:9]} is not on origin/main")
    out.append(f"ok  PR #{pr} merged as {sha[:9]}, on origin/main")
    slug = gh_json(repo, "repo", "view", "--json", "nameWithOwner")["nameWithOwner"]
    runs = gh_json(repo, "api", f"repos/{slug}/commits/{sha}/check-runs", "--jq", ".check_runs")
    problems = check_runs_ok(runs, RELEASE_CHECKS)
    if problems:
        raise Gate("; ".join(problems))
    out.append(f"ok  {len(runs)} CI check runs green on {sha[:9]}")
    prev = run(["git", "describe", "--tags", "--abbrev=0", f"{sha}^"], repo, check=False).stdout.strip()
    check_identities(repo, f"{prev}..{sha}" if prev else sha, historical=True)
    out.append(f"ok  commit identities since {prev or 'the start'}: owner noreply / GitHub only")
    problems = check_contents(version, file_at(repo, sha, "SKILL.md"), file_at(repo, sha, "CHANGELOG.md"),
                              file_at(repo, sha, f"docs/releases/{version}.md") is not None)
    if problems:
        raise Gate("; ".join(problems))
    out.append(f"ok  {sha[:9]} contains {version} (SKILL.md, CHANGELOG, release notes)")
    if git(repo, "tag", "--list", tag) or git(repo, "ls-remote", "--tags", "origin", tag):
        raise Gate(f"tag {tag} already exists (locally or on origin)")
    if run(["gh", "release", "view", tag], repo, check=False).returncode == 0:
        raise Gate(f"a GitHub release {tag} already exists")
    out.append(f"ok  {tag} is free")
    return sha, version, out


def publish(tag, pr, repo, title=None):
    sha, version, out = check(tag, pr, repo)
    check_local_tagger(repo)
    for line in out:
        print(line)
    git(repo, "tag", "-a", tag, sha, "-m", f"SPLICE87 {version}")
    if git(repo, "rev-parse", f"{tag}^{{commit}}") != sha:
        raise Gate("the new tag does not point at the verified merge commit")
    print(f"ok  tagged {tag} -> {sha[:9]}")
    git(repo, "push", "--quiet", "origin", tag)
    remote = git(repo, "ls-remote", "--tags", "origin", f"{tag}^{{}}").split()
    if not remote or remote[0] != sha:
        raise Gate(f"origin's {tag} does not resolve to {sha[:9]}; stop and inspect before any release")
    print(f"ok  pushed {tag}")
    notes = Path(repo) / "docs" / "releases" / f"{version}.md"
    notes_text = file_at(repo, sha, f"docs/releases/{version}.md")
    # A temporary file outside the checkout: in a git worktree `.git` is a file, so nothing can be written inside it.
    with tempfile.TemporaryDirectory(prefix="splice87-release-") as td:
        tmp = Path(td) / f"release-notes-{version}.md"
        tmp.write_text(notes_text)
        run(["gh", "release", "create", tag, "--verify-tag", "--latest", "--title", title or f"SPLICE87 {version}",
             "--notes-file", str(tmp)], repo)
    print(f"ok  GitHub release {tag} published (notes from {notes.relative_to(repo)} at {sha[:9]})")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["promote", "check", "publish"])
    ap.add_argument("tag")
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]))
    ap.add_argument("--title")
    ap.add_argument("--head")
    ap.add_argument("--base")
    a = ap.parse_args(argv)
    try:
        if a.action == "promote":
            promote(a.tag, a.pr, a.head, a.base, a.repo)
        elif a.action == "check":
            for line in check(a.tag, a.pr, a.repo)[2]:
                print(line)
            print("READY: every gate passed")
        else:
            publish(a.tag, a.pr, a.repo, a.title)
        return 0
    except Gate as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
