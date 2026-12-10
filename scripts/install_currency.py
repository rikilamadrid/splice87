#!/usr/bin/env python3
"""SPLICE87 install currency: is the installed skill the latest approved release, and what differs?

Standard library only (plus `git` and, when present, `gh`). Read-only: it never pulls, fetches, installs or
updates anything. `session.py startup` and `session.py status` call it; see references/environments.md.

  install_currency.py [--json] [--refresh] [--skill-dir DIR]

It reports:
- the installed version (SKILL.md metadata.version) and, for a git checkout, its commit (and whether the working
  tree has uncommitted changes);
- the latest approved release: the newest published, non-draft, non-prerelease `vX.Y.Z` GitHub release (`gh
  release list`), else the newest `vX.Y.Z` tag on the remote (`git ls-remote --tags`). Looked up online at most
  every CACHE_HOURS and cached in FILM_EDITOR_HOME/release-check.json with its timestamp. Offline, or with no
  `gh`/`git`, the answer is the cached value (with its age) or "unknown": never a failure;
- a capability inventory: the Studio registry ids (assets/studio/registry/*.json), the set of scripts/*.py and the
  number of technique cards (references/techniques/*.md "## XX1 · " headings), hashed, compared with the latest
  release's (from the checkout's own tag, else the GitHub tree) and with main as last fetched (origin/main; never
  fetched here), so capability changes are visible: "installed 1.15.0 @ ed40646; latest release v1.14.0; ...".

Validation (a separate axis; it never changes the verdict or the exit code): a checkout install is `validated` only
when its working tree is clean and HEAD is a `vX.Y.Z` release tag; a dirty tree or an untagged HEAD (a development
checkout, a branch) is `unvalidated`, and the report says so with an UNVALIDATED line. A copy install is `unknown`.

Verdicts: `current` (same version as the latest release), `ahead` (newer than the release: running from main; a
note), `outdated` (older than the latest release: `session.py startup` refuses READY without `--accept-outdated
"REASON"`), `unknown` (no release information). The update command is printed, never run:
`git -C <checkout> pull --ff-only` for a checkout install, `install.sh` from a fresh clone for a copy install.

Environment: SPLICE87_OFFLINE=1 (or the test boundary SPLICE87_APP_BOUNDARY=fake) skips every network lookup;
SPLICE87_LATEST_RELEASE=vX.Y.Z states the latest release (tests, air-gapped machines).

Exit codes: 0 current, ahead or unknown; 2 outdated; 1 usage error.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

CACHE_FILE = "release-check.json"
CACHE_HOURS = 6
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
CARD_RE = re.compile(r"^## [A-Z]{2}\d+ · ", re.M)
NET_TIMEOUT = 8
DEFAULT_REPO = "https://github.com/rikilamadrid/splice87"


def skill_dir_default():
    return Path(__file__).resolve().parents[1]


def now():
    return dt.datetime.now(dt.timezone.utc)


def semver(tag):
    m = TAG_RE.match(str(tag or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def frontmatter(skill):
    """(version, repository URL) from SKILL.md's frontmatter."""
    try:
        text = (Path(skill) / "SKILL.md").read_text()
    except OSError:
        return None, None
    head = text.split("---", 2)[1] if text.startswith("---") else ""
    ver = re.search(r'^\s*version:\s*"?([0-9]+\.[0-9]+\.[0-9]+)"?\s*$', head, re.M)
    repo = re.search(r'^\s*repository:\s*"?([^"\s]+)"?\s*$', head, re.M)
    return (ver.group(1) if ver else None), (repo.group(1) if repo else None)


def owner_repo(url):
    m = re.search(r"github\.com[/:]([^/]+)/([^/.]+)", url or "")
    return f"{m.group(1)}/{m.group(2)}" if m else None


def run(cmd, cwd=None, timeout=NET_TIMEOUT):
    """stdout of a command, or None when it is missing, fails or times out."""
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"})
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def git(skill, *args, timeout=NET_TIMEOUT):
    if not shutil.which("git"):
        return None
    return run(["git", "-C", str(skill), *args], timeout=timeout)


def checkout(skill):
    """{'commit', 'dirty'} when the skill directory is itself the top of a git checkout, else None."""
    top = git(skill, "rev-parse", "--show-toplevel", timeout=5)
    if not top:
        return None
    try:
        if Path(top.strip()).resolve() != Path(skill).resolve():
            return None
    except OSError:
        return None
    head = (git(skill, "rev-parse", "--short", "HEAD", timeout=5) or "").strip()
    status = git(skill, "status", "--porcelain", "--untracked-files=no", timeout=10)
    tags = [t for t in (git(skill, "tag", "--points-at", "HEAD", timeout=5) or "").split() if semver(t)]
    return {"commit": head or None, "dirty": bool(status and status.strip()),
            "release_tag": max(tags, key=semver) if tags else None}


def validation(co):
    """{'state': validated | unvalidated | unknown, 'reasons': [...]}: only a clean checkout at a release tag is a
    validated runtime. Informational: startup keeps its own rules (it refuses only an outdated install)."""
    if not co:
        return {"state": "unknown", "reasons": ["a copy install: its state cannot be checked against a release"]}
    reasons = []
    if co.get("dirty"):
        reasons.append("the working tree has uncommitted changes")
    if not co.get("release_tag"):
        reasons.append(f"HEAD {co.get('commit') or '?'} is not a release tag")
    return {"state": "unvalidated" if reasons else "validated", "reasons": reasons}


# ---------------------------------------------------------------- capability inventory

def summarise(scripts, registry, cards):
    scripts, registry = sorted(set(scripts)), sorted(set(registry))
    blob = json.dumps({"scripts": scripts, "registry": registry, "technique_cards": cards}, sort_keys=True)
    return {"scripts": scripts, "registry": registry, "technique_cards": cards,
            "hash": hashlib.sha256(blob.encode()).hexdigest()[:12]}


def local_inventory(skill):
    skill = Path(skill)
    scripts = [p.name for p in (skill / "scripts").glob("*.py")]
    registry = [p.stem for p in (skill / "assets" / "studio" / "registry").glob("*.json")]
    cards = sum(len(CARD_RE.findall(p.read_text(errors="replace")))
                for p in (skill / "references" / "techniques").glob("*.md"))
    return summarise(scripts, registry, cards)


def git_inventory(skill, ref):
    """Inventory of a ref in the checkout's own object store (no fetch). None when the ref is not there."""
    if not git(skill, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", timeout=5):
        return None
    names = git(skill, "ls-tree", "--name-only", ref, "scripts/", "assets/studio/registry/", timeout=10)
    if names is None:
        return None
    scripts = [Path(n).name for n in names.split() if n.startswith("scripts/") and n.endswith(".py")]
    registry = [Path(n).stem for n in names.split() if n.startswith("assets/studio/registry/") and n.endswith(".json")]
    counts = git(skill, "grep", "-c", "-E", r"^## [A-Z]{2}[0-9]+ · ", ref, "--", "references/techniques", timeout=10)
    cards = sum(int(l.rsplit(":", 1)[1]) for l in (counts or "").splitlines() if l.rsplit(":", 1)[-1].isdigit())
    return summarise(scripts, registry, cards)


def remote_inventory(repo, ref):
    """Inventory of a ref from the GitHub tree API (one `gh api` call); technique cards are not counted."""
    if not repo or not shutil.which("gh"):
        return None
    out = run(["gh", "api", f"repos/{repo}/git/trees/{ref}?recursive=1"], timeout=NET_TIMEOUT * 2)
    try:
        tree = [t["path"] for t in json.loads(out)["tree"]] if out else None
    except (ValueError, KeyError, TypeError):
        tree = None
    if tree is None:
        return None
    scripts = [Path(p).name for p in tree if re.fullmatch(r"scripts/[^/]+\.py", p)]
    registry = [Path(p).stem for p in tree if re.fullmatch(r"assets/studio/registry/[^/]+\.json", p)]
    inv = summarise(scripts, registry, None)
    inv["source"] = "github"
    return inv


def diff(installed, other):
    if not other:
        return None
    d = {"scripts_added": sorted(set(installed["scripts"]) - set(other["scripts"])),
         "scripts_missing": sorted(set(other["scripts"]) - set(installed["scripts"])),
         "registry_added": sorted(set(installed["registry"]) - set(other["registry"])),
         "registry_missing": sorted(set(other["registry"]) - set(installed["registry"]))}
    if other.get("technique_cards") is not None:
        d["technique_cards_delta"] = installed["technique_cards"] - other["technique_cards"]
    d["same"] = installed["hash"] == other["hash"]
    return d


# ---------------------------------------------------------------- latest release

def offline():
    return os.environ.get("SPLICE87_OFFLINE") == "1" or os.environ.get("SPLICE87_APP_BOUNDARY") == "fake"


def cache_path():
    return data_home() / CACHE_FILE


def read_cache():
    try:
        doc = json.loads(cache_path().read_text())
        dt.datetime.fromisoformat(doc["checked_at"])
        return doc if semver(doc.get("latest")) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_cache(doc):
    p = cache_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=1))
        os.replace(tmp, p)
    except OSError:
        pass                                      # a cache that cannot be written is only a slower next start


def lookup_latest(repo_url):
    """(tag, source) from GitHub releases, else remote tags; (None, None) offline."""
    repo = owner_repo(repo_url)
    if repo and shutil.which("gh"):
        out = run(["gh", "release", "list", "--repo", repo, "--exclude-drafts", "--exclude-pre-releases",
                   "--limit", "30", "--json", "tagName"])
        try:
            tags = [r["tagName"] for r in json.loads(out)] if out else []
        except (ValueError, KeyError, TypeError):
            tags = []
        tags = [t for t in tags if semver(t)]
        if tags:
            return max(tags, key=semver), "github-release"
    if repo_url and shutil.which("git"):
        out = run(["git", "ls-remote", "--tags", "--refs", repo_url if repo_url.endswith(".git") else repo_url + ".git"])
        tags = [l.split("refs/tags/", 1)[1] for l in (out or "").splitlines() if "refs/tags/" in l]
        tags = [t for t in tags if semver(t)]
        if tags:
            return max(tags, key=semver), "git-tags"
    return None, None


def latest_release(repo_url, refresh=False):
    """{'latest', 'source', 'checked_at', 'age_hours', 'cached', 'inventory'?}; latest None when unknown."""
    forced = os.environ.get("SPLICE87_LATEST_RELEASE")
    if forced:
        return {"latest": forced if semver(forced) else None, "source": "SPLICE87_LATEST_RELEASE",
                "checked_at": now().isoformat(), "age_hours": 0.0, "cached": False}
    cached = read_cache()
    age = None
    if cached:
        age = (now() - dt.datetime.fromisoformat(cached["checked_at"])).total_seconds() / 3600
        if age < CACHE_HOURS and not refresh:
            return {**cached, "age_hours": round(age, 1), "cached": True}
    if not offline():
        tag, source = lookup_latest(repo_url)
        if tag:
            doc = {"latest": tag, "source": source, "checked_at": now().isoformat(), "repository": repo_url}
            write_cache(doc)
            return {**doc, "age_hours": 0.0, "cached": False}
    if cached:
        return {**cached, "age_hours": round(age, 1), "cached": True, "stale": True}
    return {"latest": None, "source": "offline" if offline() else "unreachable", "checked_at": None,
            "age_hours": None, "cached": False}


def release_inventory(skill, repo_url, tag, co):
    if not tag:
        return None
    if co:
        inv = git_inventory(skill, f"refs/tags/{tag}")
        if inv:
            inv["source"] = "checkout tag"
            return inv
    cached = read_cache()
    if cached and cached.get("latest") == tag and cached.get("inventory"):
        return cached["inventory"]
    if offline():
        return None
    inv = remote_inventory(owner_repo(repo_url), tag)
    if inv and cached and cached.get("latest") == tag:
        write_cache({**cached, "inventory": inv})
    return inv


# ---------------------------------------------------------------- report

def update_command(skill, co, tag):
    if co:
        return f'git -C "{skill}" pull --ff-only'
    ref = f" --branch {tag}" if tag else ""
    return (f"git clone{ref} {DEFAULT_REPO}.git <new folder> && <new folder>/install.sh --replace-existing "
            "(a copy install: replace it with a checkout, then update with `install.sh update`)")


def check(skill=None, refresh=False):
    skill = Path(skill or skill_dir_default()).resolve()
    version, repo_url = frontmatter(skill)
    repo_url = repo_url or DEFAULT_REPO
    co = checkout(skill)
    installed = local_inventory(skill)
    rel = latest_release(repo_url, refresh)
    tag = rel.get("latest")
    mine, theirs = semver(f"v{version}" if version else None), semver(tag)
    if not mine or not theirs:
        verdict = "unknown"
    elif mine < theirs:
        verdict = "outdated"
    elif mine > theirs:
        verdict = "ahead"
    else:
        verdict = "current"
    rinv = release_inventory(skill, repo_url, tag, co)
    main_inv = git_inventory(skill, "refs/remotes/origin/main") if co else None
    behind_main = None
    if co and main_inv:
        n = git(skill, "rev-list", "--count", "HEAD..refs/remotes/origin/main", timeout=5)
        behind_main = int(n) if n and n.strip().isdigit() else None
    return {"skill_dir": str(skill), "version": version, "install": "checkout" if co else "copy",
            "commit": (co or {}).get("commit"), "dirty": (co or {}).get("dirty"), "repository": repo_url,
            "release_tag": (co or {}).get("release_tag"), "validation": validation(co),
            "release": rel, "verdict": verdict, "inventory": installed,
            "vs_release": diff(installed, rinv), "release_inventory_source": (rinv or {}).get("source"),
            "vs_main": diff(installed, main_inv), "main_commits_ahead": behind_main,
            "update_command": update_command(skill, co, tag)}


def _names(xs, n=6):
    return ", ".join(xs[:n]) + (f" (+{len(xs) - n} more)" if len(xs) > n else "")


def summary_lines(r):
    """Human lines for startup/status. The first is the headline."""
    at = f" @ {r['commit']}" + (" (uncommitted changes)" if r.get("dirty") else "") if r.get("commit") else " (copy install)"
    rel = r["release"]
    if rel.get("latest"):
        age = rel.get("age_hours")
        when = "" if not rel.get("cached") else f", checked {age:.0f} h ago" + (" (offline since)" if rel.get("stale") else "")
        latest = f"latest release {rel['latest']} ({rel['source']}{when})"
    else:
        latest = "latest release unknown (offline or unreachable; not a failure)"
    lines = [f"installed {r['version'] or '?'}{at}; {latest}; capabilities {r['inventory']['hash']} "
             f"({len(r['inventory']['scripts'])} scripts, {len(r['inventory']['registry'])} registry, "
             f"{r['inventory']['technique_cards']} technique cards)"]
    d = r.get("vs_release")
    if d and not d["same"]:
        parts = []
        if d["scripts_added"]:
            parts.append(f"{len(d['scripts_added'])} scripts not in the release: {_names(d['scripts_added'])}")
        if d["scripts_missing"]:
            parts.append(f"the release has {len(d['scripts_missing'])} scripts not installed: {_names(d['scripts_missing'])}")
        if d["registry_added"]:
            parts.append(f"registry +{len(d['registry_added'])}: {_names(d['registry_added'])}")
        if d["registry_missing"]:
            parts.append(f"registry missing {len(d['registry_missing'])}: {_names(d['registry_missing'])}")
        if d.get("technique_cards_delta"):
            parts.append(f"technique cards {d['technique_cards_delta']:+d}")
        if parts:
            lines.append(f"vs {rel['latest']}: " + "; ".join(parts))
    m = r.get("vs_main")
    if m and (m["scripts_missing"] or m["registry_missing"] or r.get("main_commits_ahead")):
        bits = []
        if r.get("main_commits_ahead"):
            bits.append(f"{r['main_commits_ahead']} commits not installed")
        if m["scripts_missing"]:
            bits.append(f"{len(m['scripts_missing'])} newer scripts: {_names(m['scripts_missing'])}")
        if m["registry_missing"]:
            bits.append(f"{len(m['registry_missing'])} newer registry entries: {_names(m['registry_missing'])}")
        lines.append("main (as last fetched; not fetched now) has " + "; ".join(bits))
    if r["verdict"] == "outdated":
        lines.append(f"WARNING: outdated install — {r['version']} is older than the latest approved release "
                     f"{rel['latest']}. Update (never done automatically): {r['update_command']}")
    elif r["verdict"] == "ahead":
        lines.append(f"note: newer than the latest release (running from main or an unreleased build)")
    v = r.get("validation") or {}
    if v.get("state") == "unvalidated":
        lines.append("UNVALIDATED: this runtime is not a clean release checkout (" + "; ".join(v["reasons"]) + "). "
                     "It runs as it is; a validated runtime is a clean checkout of a vX.Y.Z tag, kept apart from "
                     "development work")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--refresh", action="store_true", help="look the latest release up now, ignoring the cache")
    ap.add_argument("--skill-dir", help="the installed skill to check (default: this script's skill)")
    a = ap.parse_args(argv)
    r = check(a.skill_dir, a.refresh)
    if a.json:
        print(json.dumps(r, indent=1))
    else:
        for line in summary_lines(r):
            print(line)
        print(f"verdict: {r['verdict']}")
    return 2 if r["verdict"] == "outdated" else 0


if __name__ == "__main__":
    sys.exit(main())
