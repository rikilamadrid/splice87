#!/usr/bin/env python3
"""Worktree lifecycle for SPLICE87 maintainers: allocate worktrees in one place, see all of them, retire them only when
nothing can be lost.

  python3 tools/worktrees.py list [--json]             every worktree with its lifecycle state; exits 3 over budget
  python3 tools/worktrees.py allocate NAME [--base REF] [--branch BRANCH]
                                                        new branch + worktree under the managed root, with an owner record
  python3 tools/worktrees.py complete PATH [--clear | --adopt]    mark a managed worktree's current branch and HEAD complete
  python3 tools/worktrees.py retire PATH... | --completed | --all-retireable [--bundle FILE]... [--apply]
                                                        dry run unless --apply; writes a JSON receipt
  python3 tools/worktrees.py prune [--dry-run]         forget registrations whose directory is gone

Common options: --repo DIR (default: the current directory), --upstream REF (default origin/main),
--min-age-hours N (default 24).

THE REGISTRY is git's own worktree metadata (`git worktree list`). The owner and completion records live in each
worktree's private git dir (`git rev-parse --git-dir`) and git removes them with the worktree. For unattended
retirement, schedule `retire --completed --apply` from outside the worktrees. It rechecks all retirement gates
and only considers worktrees explicitly marked complete at their current attached branch and HEAD.
Use `complete --adopt` for a clean, idle, manually created worktree after moving it under the managed root.
Pathfinder ticket worktrees (any path under a
`.pathfinder/worktrees/` folder, or any `ticket/*` branch, whether or not a `refs/pathfinder/claims/<key>` ref still
exists, and in bare repositories too) belong to Pathfinder and are always KEEP here.

THE MANAGED ROOT is `<repo-parent>/<repo-name>-worktrees`, or $SPLICE87_WORKTREE_ROOT. `allocate` refuses a root inside
a temporary directory (/tmp, /private/tmp, /var/tmp, $TMPDIR): those are cleared by the OS and invisible to people.

LIFECYCLE STATES
  ACTIVE        a process has its cwd inside, or something changed in the last --min-age-hours
  RETIREABLE    every retirement gate passes
  KEEP(reason)  the main checkout, a locked or Pathfinder-claimed worktree, uncommitted or ignored work, commits that
                exist nowhere else, or a check that could not run
  MISSING       registered, but the directory is gone (`prune` forgets it)
  UNAVAILABLE   absent because its volume is not mounted (under a mount root such as /Volumes/<name> whose volume is
                not mounted, or under an absent top-level folder); `prune` refuses rather than forget it. Mount roots:
                $SPLICE87_MOUNT_ROOTS (os.pathsep-separated), default /Volumes, /media, /mnt, /run/media

RETIREMENT GATES (all re-checked for each worktree immediately before removal; any doubt skips it)
  not the main checkout, not locked, not Pathfinder-claimed; HEAD is on a remote-tracking branch, OR every commit
  ahead of --upstream is patch-equivalent in it (`git cherry`) and there are no unpublished merges, OR HEAD is in a
  bundle given with --bundle that passes
  `git bundle verify`; no tracked or untracked changes; no ignored files other than caches; no process cwd inside
  (`lsof`; if lsof cannot run, nothing is retired); nothing modified in the last --min-age-hours.
  Removal is plain `git worktree remove` (never --force), so git itself refuses anything dirty. Branches are never
  deleted. Nothing is fetched: remote state is the remote-tracking refs as they are now.

BUDGET: `list` exits 3 and warns when linked worktrees exceed $SPLICE87_WORKTREE_BUDGET (default 20) or any worktree
lives in a temporary directory, so CI, doctor checks and hand-offs can enforce it.
Standard library plus git (and lsof, best effort).
"""
import argparse
import datetime
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CACHE_PARTS = {"__pycache__", ".DS_Store", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules"}
CACHE_SUFFIXES = (".pyc", ".pyo")
OWNER_FILE = "splice87-owner.json"
COMPLETION_FILE = "splice87-completion.json"
DEFAULT_BUDGET = 20
DEFAULT_MIN_AGE_HOURS = 24.0
DEFAULT_UPSTREAM = "origin/main"
BUDGET_EXIT = 3
SKIP_EXIT = 2
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class Refusal(Exception):
    pass


def git(repo, *args):
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return p.returncode, p.stdout.rstrip("\n"), p.stderr.strip()


def real(path):
    return os.path.realpath(str(path))


def inside(path, root):
    path, root = real(path), real(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def temp_roots():
    roots = {"/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp", tempfile.gettempdir()}
    if os.environ.get("TMPDIR"):
        roots.add(os.environ["TMPDIR"])
    return sorted({real(r) for r in roots})


def mount_roots():
    raw = os.environ.get("SPLICE87_MOUNT_ROOTS")
    roots = raw.split(os.pathsep) if raw else ["/Volumes", "/media", "/mnt", "/run/media"]
    return [os.path.abspath(r) for r in roots if r]


def unavailable_volume(path):
    """The unmounted volume an absent path lives on (so the worktree may still exist there), else None."""
    path = os.path.abspath(str(path))
    parts = Path(path).parts
    if len(parts) > 1 and not os.path.lexists(os.path.join(parts[0], parts[1])):
        return os.path.join(parts[0], parts[1])
    for root in mount_roots():
        if path.startswith(root.rstrip(os.sep) + os.sep):
            volume = os.path.join(root, Path(os.path.relpath(path, root)).parts[0])
            if not os.path.isdir(volume) or not os.path.ismount(volume):
                return volume
    return None


def process_cwds():
    """Working directories of running processes, or None when they cannot be read (treated as doubt)."""
    try:
        p = subprocess.run(["lsof", "-n", "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode and not p.stdout:
        return None
    return [line[1:] for line in p.stdout.splitlines() if line.startswith("n")]


def now():
    return time.time()


def iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds") if ts else None


# --- the registry: git's own worktree metadata -------------------------------------------------------------------

def registered(repo):
    rc, out, err = git(repo, "worktree", "list", "--porcelain")
    if rc:
        raise Refusal(f"not a git repository or git worktree list failed: {err}")
    entries = []
    for block in out.strip().split("\n\n"):
        fields = {}
        for line in block.splitlines():
            key, _, value = line.partition(" ")
            fields[key] = value
        if "worktree" in fields:
            entries.append(fields)
    return entries


def private_dirs(common):
    """{real worktree path: its private git dir} from <common>/worktrees/*/gitdir (works for missing worktrees too)."""
    found = {}
    base = Path(common) / "worktrees"
    if base.is_dir():
        for d in base.iterdir():
            try:
                target = Path((d / "gitdir").read_text().strip())
            except OSError:
                continue
            if not target.is_absolute():
                target = d / target
            found[real(target.parent)] = d
    return found


class Context:
    def __init__(self, repo, upstream=DEFAULT_UPSTREAM, min_age_hours=DEFAULT_MIN_AGE_HOURS, bundles=()):
        self.repo = real(repo)
        rc, out, err = git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if rc:
            raise Refusal(f"not a git repository: {self.repo} ({err})")
        self.common = Path(out.strip())
        entries = registered(self.repo)
        self.main = real(entries[0]["worktree"]) if entries and "bare" not in entries[0] else None
        self.managed = Path(os.environ.get("SPLICE87_WORKTREE_ROOT")
                            or Path(self.main or self.repo).parent / f"{Path(self.main or self.repo).name}-worktrees")
        self.temps = temp_roots()
        self.upstream = upstream
        self.upstream_ok = git(self.repo, "rev-parse", "--verify", "--quiet", f"{upstream}^{{commit}}")[0] == 0
        self.min_age = float(min_age_hours) * 3600
        self.bundle_heads = verify_bundles(self.repo, bundles)
        self.cwds = None
        self.private = {}

    def refresh(self):
        self.private = private_dirs(self.common)
        if self.main:
            self.private.setdefault(self.main, self.common)
        self.cwds = process_cwds()
        return registered(self.repo)


def verify_bundles(repo, files):
    heads = {}
    for f in files:
        f = real(f)
        rc, _, err = git(repo, "bundle", "verify", f)
        if rc:
            raise Refusal(f"bundle {f} does not verify: {err.splitlines()[-1] if err else 'git bundle verify failed'}")
        rc, out, err = git(repo, "bundle", "list-heads", f)
        if rc:
            raise Refusal(f"cannot list the heads of bundle {f}: {err}")
        heads[f] = {line.split()[0] for line in out.splitlines() if line.strip()}
    return heads


# --- one worktree --------------------------------------------------------------------------------------------------

def location(path, ctx):
    if any(inside(path, t) for t in ctx.temps):
        return "temp"
    if inside(path, ctx.managed):
        return "managed"
    return "other"


def newest_mtime(path, private):
    newest = 0.0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in CACHE_PARTS and d != ".git"]
        for name in files:
            try:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError:
                pass
    if private:
        try:
            newest = max(newest, os.stat(Path(private) / "logs" / "HEAD").st_mtime)
        except OSError:
            pass
    return newest


def is_cache(rel):
    rel = rel.rstrip("/")
    return bool(set(Path(rel).parts) & CACHE_PARTS) or rel.endswith(CACHE_SUFFIXES)


def read_record(private, filename):
    try:
        record = json.loads((Path(private) / filename).read_text())
    except (OSError, ValueError, TypeError):
        return None
    return record if isinstance(record, dict) else None


def pathfinder_claim(path, branch, ctx):
    """A label for a Pathfinder worktree (a path under any .pathfinder/worktrees/ folder, or a ticket/* branch), else
    None. The claim ref is reported, never required: Pathfinder owns these worktrees, so they are always kept."""
    parts = Path(path).parts
    for n in range(len(parts) - 2):
        if parts[n:n + 2] == (".pathfinder", "worktrees"):
            key = parts[n + 2]
            has_ref = git(ctx.repo, "show-ref", "--verify", "--quiet", f"refs/pathfinder/claims/{key}")[0] == 0
            return key + ("" if has_ref else " (no claim ref)")
    if branch and branch.startswith("ticket/"):
        return f"branch {branch}"
    return None


def preservation(path, head, ctx):
    """(where HEAD's work is preserved or None, remote branches containing HEAD, ahead count, unique count)."""
    rc, out, _ = git(path, "for-each-ref", "--contains", head, "--format=%(refname)", "refs/remotes")
    remotes = [r.removeprefix("refs/remotes/") for r in out.split() if not r.endswith("/HEAD")] if rc == 0 else []
    ahead = unique = None
    if ctx.upstream_ok:
        rc, out, _ = git(path, "rev-list", "--count", f"{ctx.upstream}..{head}")
        ahead = int(out) if rc == 0 and out.strip().isdigit() else None
        rc, out, _ = git(path, "cherry", ctx.upstream, head)
        unique = sum(1 for line in out.splitlines() if line.startswith("+")) if rc == 0 else None
    if remotes:
        return f"remote branch {remotes[0]}", remotes, ahead, unique
    if ahead == 0:
        return f"ancestor of {ctx.upstream}", remotes, ahead, unique
    if unique == 0:
        # Merge commits are omitted by git cherry and can carry unique conflict resolutions.
        rc, merges, _ = git(path, "rev-list", "--merges", "--max-count=1", f"{ctx.upstream}..{head}")
        if rc == 0 and not merges:
            return f"patch-equivalent in {ctx.upstream}", remotes, ahead, unique
    for bundle, heads in ctx.bundle_heads.items():
        if head in heads or any(git(path, "merge-base", "--is-ancestor", head, h)[0] == 0 for h in heads):
            return f"bundle {bundle}", remotes, ahead, unique
    return None, remotes, ahead, unique


def assess(entry, ctx):
    path = real(entry["worktree"])
    private = ctx.private.get(path)
    info = {
        "path": path,
        "branch": entry["branch"].removeprefix("refs/heads/") if entry.get("branch") else None,
        "head": entry.get("HEAD"),
        "location": location(path, ctx),
        "main": path == ctx.main,
        "exists": os.path.isdir(path),
        "locked": "locked" in entry,
        "owner": read_record(private, OWNER_FILE) if private and path != ctx.main else None,
        "completion": read_record(private, COMPLETION_FILE) if private and path != ctx.main else None,
        "tracked_changes": None, "untracked": None, "ignored_non_cache": None,
        "ahead": None, "unique": None, "on_remote": [], "preserved_by": None,
        "last_modified": None, "process_inside": None, "blockers": [],
    }
    active, keep = [], []
    if info["main"]:
        info.update(state="KEEP(main checkout)")
        info["blockers"] = ["main checkout"]
        return info
    claim = pathfinder_claim(path, info["branch"], ctx)
    if not info["exists"]:
        volume = unavailable_volume(entry["worktree"])
        if volume:
            info.update(state=f"UNAVAILABLE(volume {volume} not mounted)")
            info["blockers"] = [f"volume {volume} not mounted; never pruned"]
        else:
            info.update(state="MISSING")
            info["blockers"] = ["directory missing (prune forgets it)"]
        if claim:
            info["blockers"].append(f"pathfinder claim {claim}")
        return info
    if info["locked"]:
        keep.append("locked" + (f": {entry['locked']}" if entry.get("locked") else ""))
    if claim:
        keep.append(f"pathfinder claim {claim}")

    if ctx.cwds is None:
        keep.append("process check unavailable (lsof)")
    else:
        info["process_inside"] = any(inside(c, path) for c in ctx.cwds)
        if info["process_inside"]:
            active.append("a process has its cwd inside")

    newest = newest_mtime(path, private)
    info["last_modified"] = iso(newest)
    if newest > now() - ctx.min_age:
        active.append(f"modified within {ctx.min_age / 3600:g}h")

    rc, out, err = git(path, "status", "--porcelain", "--ignored", "--untracked-files=all")
    if rc:
        keep.append(f"git status failed: {err[:120]}")
    else:
        lines = out.splitlines()
        info["tracked_changes"] = sum(1 for line in lines if line and not line.startswith(("??", "!!")))
        info["untracked"] = sum(1 for line in lines if line.startswith("??"))
        ignored = [line[3:] for line in lines if line.startswith("!!") and not is_cache(line[3:])]
        info["ignored_non_cache"] = len(ignored)
        if info["tracked_changes"]:
            keep.append(f"{info['tracked_changes']} tracked change(s)")
        if info["untracked"]:
            keep.append(f"{info['untracked']} untracked file(s)")
        if ignored:
            keep.append(f"ignored non-cache files: {', '.join(ignored[:3])}")

    rc, head, _ = git(path, "rev-parse", "--verify", "HEAD")
    if rc:
        keep.append("no readable HEAD")
    else:
        head = head.strip()
        info["head"] = head
        where, remotes, ahead, unique = preservation(path, head, ctx)
        info.update(preserved_by=where, on_remote=remotes, ahead=ahead, unique=unique)
        if not where:
            keep.append(f"commits exist nowhere else ({unique if unique is not None else '?'} unique vs "
                        f"{ctx.upstream}{'' if ctx.upstream_ok else ', which is missing'})")

    info["blockers"] = active + keep
    if active:
        info["state"] = "ACTIVE"
    elif keep:
        info["state"] = f"KEEP({'; '.join(keep)})"
    else:
        info["state"] = "RETIREABLE"
    return info


def survey(ctx):
    return [assess(e, ctx) for e in ctx.refresh()]


# --- commands ------------------------------------------------------------------------------------------------------

def budget():
    raw = os.environ.get("SPLICE87_WORKTREE_BUDGET", "")
    if not raw:
        return DEFAULT_BUDGET
    if not raw.isdigit():
        raise Refusal(f"SPLICE87_WORKTREE_BUDGET must be a whole number, got {raw!r}")
    return int(raw)


def budget_problems(infos):
    linked = [i for i in infos if not i["main"]]
    limit = budget()
    problems = []
    if len(linked) > limit:
        problems.append(f"{len(linked)} worktrees exceed the budget of {limit} (SPLICE87_WORKTREE_BUDGET)")
    temps = [i["path"] for i in linked if i["location"] == "temp"]
    if temps:
        problems.append(f"{len(temps)} worktree(s) in a temporary directory: {', '.join(temps[:5])}")
    return problems, len(linked), limit


def age_text(info):
    owner = info.get("owner") or {}
    created = owner.get("created")
    who = owner.get("harness") or owner.get("user") or "-"
    return f"{who}@{created[:16]}" if created else "-"


def cmd_list(a, ctx):
    infos = survey(ctx)
    problems, count, limit = budget_problems(infos)
    if a.json:
        print(json.dumps({"repo": ctx.main or ctx.repo, "managed_root": str(ctx.managed), "upstream": ctx.upstream,
                          "count": count, "budget": limit, "budget_problems": problems, "worktrees": infos}, indent=2))
    else:
        for i in infos:
            counts = "-" if i["tracked_changes"] is None else \
                f"{i['tracked_changes']}/{i['untracked']}/{i['ignored_non_cache']}"
            ahead = "-" if i["ahead"] is None else f"+{i['ahead']}/{i['unique']}u"
            remote = "remote" if i["on_remote"] else "local"
            print(f"{i['state'][:60]:<60} {i['location']:<8} {(i['branch'] or '(detached)')[:40]:<40} {ahead:<9} "
                  f"{counts:<8} {remote:<6} {(i['last_modified'] or '-')[:16]:<16} {age_text(i):<30} {i['path']}")
        states = {}
        for i in infos:
            states[i["state"].split("(")[0]] = states.get(i["state"].split("(")[0], 0) + 1
        print(f"{count} linked worktree(s), budget {limit}; " + ", ".join(f"{k} {v}" for k, v in sorted(states.items())))
        print("columns: state, location, branch, ahead/unique vs upstream, tracked/untracked/ignored, remote, "
              "last modified, owner@created, path", file=sys.stderr)
    if problems:
        for p in problems:
            print(f"WARNING: {p}", file=sys.stderr)
        print("Retire what is finished: python3 tools/worktrees.py retire --all-retireable  (dry run; add --apply), "
              "then python3 tools/worktrees.py prune", file=sys.stderr)
        return BUDGET_EXIT
    return 0


def receipt_path(ctx, applied):
    stamp = time.strftime("%Y%m%dT%H%M%S")
    return ctx.common / "splice87-worktrees" / "receipts" / f"retire-{stamp}-{'applied' if applied else 'dryrun'}.json"


def worktree_identity(info):
    return {key: info.get(key) for key in ("path", "branch", "head")}


def cmd_complete(a, ctx):
    target = real(a.path)
    if target == ctx.main or not inside(target, ctx.managed):
        raise Refusal("completion is for managed linked worktrees")
    entry = next((e for e in ctx.refresh() if real(e["worktree"]) == target), None)
    private = ctx.private.get(target)
    if entry is None or private is None:
        raise Refusal("not a registered managed worktree")
    marker = private / COMPLETION_FILE
    if a.clear:
        marker.unlink(missing_ok=True)
        print(f"cleared completion for {target}")
        return 0
    info = assess(entry, ctx)
    if not info["branch"]:
        raise Refusal("completion requires an attached branch")
    if (not info["exists"] or info["locked"] or not info["head"]
            or info["tracked_changes"] is None or pathfinder_claim(target, info["branch"], ctx)):
        raise Refusal("completion requires an available, unlocked managed checkout")
    if not info["owner"]:
        if not a.adopt:
            raise Refusal("completion requires an owner record; use --adopt for a clean, inactive legacy checkout")
        if (info["process_inside"] is not False
                or any(info[key] != 0 for key in ("tracked_changes", "untracked", "ignored_non_cache"))):
            raise Refusal("legacy worktree adoption requires a clean checkout and a verified idle process state")
        # `git ls-files -v`: S is skip-worktree, a lower-case letter is assume-unchanged. git status hides their edits.
        rc, out, _ = git(target, "ls-files", "-v")
        if rc or any(line[:1] == "S" or line[:1].islower() for line in out.splitlines()):
            raise Refusal("legacy worktree adoption refused: files marked skip-worktree or assume-unchanged can hide edits")
        adopted = dict(owner_record(), branch=info["branch"], base=info["head"], path=target, adopted=True)
        try:
            with (private / OWNER_FILE).open("x") as handle:
                json.dump(adopted, handle, indent=2)
                handle.write("\n")
        except FileExistsError as e:
            raise Refusal("an owner record appeared during adoption; rerun the completion check") from e
    record = dict(worktree_identity(info), completed=iso(now()))
    with tempfile.NamedTemporaryFile(mode="w", dir=private, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(json.dumps(record, indent=2) + "\n")
            handle.close()
            temporary.replace(marker)
        finally:
            temporary.unlink(missing_ok=True)
    print(f"marked complete {target} at {info['head']}; retire --completed will recheck eligibility")
    return 0


def cmd_retire(a, ctx):
    if sum((bool(a.paths), a.all_retireable, a.completed)) != 1:
        raise Refusal("give exactly one of worktree paths, --completed, or --all-retireable")
    if a.completed:
        ctx.refresh()
        targets = [p for p, private in ctx.private.items()
                   if p != ctx.main and inside(p, ctx.managed) and (private / COMPLETION_FILE).is_file()]
        if not targets and not a.receipt:
            print("no completed worktrees queued")
            return 0
    elif a.all_retireable:
        targets = [i["path"] for i in survey(ctx) if i["state"] == "RETIREABLE"]
    else:
        targets = [real(p) for p in a.paths]
    retired, skipped = [], []
    for target in targets:
        entries = {real(e["worktree"]): e for e in ctx.refresh()}       # fresh registry and process list per target
        entry = entries.get(target)
        if entry is None:
            skipped.append({"path": target, "why": "not a registered worktree of this repository"})
            continue
        info = assess(entry, ctx)
        if info["state"] != "RETIREABLE":
            skipped.append({"path": target, "why": "; ".join(info["blockers"]) or info["state"]})
            continue
        if a.completed and (not info["branch"] or not info["owner"] or not info["completion"]
                            or worktree_identity(info) != worktree_identity(info["completion"])):
            skipped.append({"path": target, "why": "completion record does not match the current checkout"})
            continue
        if a.apply:
            rc, _, err = git(ctx.main or ctx.repo, "worktree", "remove", target)     # never --force
            if rc:
                skipped.append({"path": target, "why": f"git refused: {err[:200]}"})
                continue
        retired.append({"path": target, "branch": info["branch"], "head": info["head"],
                        "preserved_by": info["preserved_by"], "owner": info["owner"]})
    report = {"applied": a.apply, "at": iso(now()), "repo": ctx.main or ctx.repo, "upstream": ctx.upstream,
              "bundles": sorted(ctx.bundle_heads), "min_age_hours": ctx.min_age / 3600,
              "retired": retired, "skipped": skipped, "branches_deleted": []}
    out = Path(a.receipt) if a.receipt else receipt_path(ctx, a.apply)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"{'RETIRED' if a.apply else 'WOULD RETIRE (dry run; add --apply)'} {len(retired)}; skipped {len(skipped)}")
    for r in retired:
        print(f"  {'retired' if a.apply else 'would retire'} {r['path']} [{r['branch'] or 'detached'}] "
              f"preserved by {r['preserved_by']}")
    for s in skipped:
        print(f"  skip {s['path']} :: {s['why']}")
    print(f"receipt: {out}")
    return SKIP_EXIT if skipped and a.paths else 0


def cmd_prune(a, ctx):
    entries = ctx.refresh()
    absent = [e for e in entries if not os.path.isdir(real(e["worktree"]))]
    offline = [real(e["worktree"]) for e in absent if unavailable_volume(e["worktree"]) and "locked" not in e]
    if offline:
        raise Refusal("on a volume that is not mounted, so git would wrongly forget them: " + ", ".join(offline)
                      + ". Mount the volume, or keep them with `git worktree lock --reason 'offline volume' PATH`, "
                      "then prune again; nothing pruned")
    missing = {real(e["worktree"]) for e in absent if not unavailable_volume(e["worktree"])}
    by_id = {Path(d).name: p for p, d in ctx.private.items() if d != ctx.common}
    rc, out, err = git(ctx.repo, "worktree", "prune", "--dry-run", "--verbose")
    if rc:
        raise Refusal(f"git worktree prune --dry-run failed: {err}")
    planned = re.findall(r"^Removing worktrees/([^:]+):", out + "\n" + err, re.M)
    doubtful = [i for i in planned if by_id.get(i) not in missing]
    if doubtful:
        raise Refusal(f"git would prune entries whose directory is not known to be gone: {', '.join(doubtful)}; "
                      "nothing pruned")
    if not planned:
        print("nothing to prune")
        return 0
    for i in planned:
        print(f"  {'would prune' if a.dry_run else 'pruning'} {by_id[i]} (worktrees/{i})")
    if a.dry_run:
        return 0
    rc, out, err = git(ctx.repo, "worktree", "prune", "--verbose")
    if rc:
        raise Refusal(f"git worktree prune failed: {err}")
    gone = [p for p in missing if p not in {real(e["worktree"]) for e in registered(ctx.repo)}]
    print(f"pruned {len(gone)} registration(s) whose directory was gone; branches untouched")
    return 0


def owner_record():
    record = {"user": getpass.getuser(), "created": iso(now())}
    if os.environ.get("CLAUDECODE"):
        record["harness"] = "claude-code"
    elif any(k.startswith("CODEX_") for k in os.environ):
        record["harness"] = "codex"
    ppid = os.getppid()
    try:
        started = subprocess.run(["ps", "-o", "lstart=", "-p", str(ppid)], capture_output=True, text=True,
                                 timeout=10).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        started = ""
    if started:
        record.update(invoker_pid=ppid, invoker_started=started)
    return record


def cmd_allocate(a, ctx):
    if not NAME_RE.fullmatch(a.name) or ".." in a.name:
        raise Refusal(f"worktree name {a.name!r} must be letters, digits, '.', '_' or '-'")
    root = Path(real(ctx.managed))
    for t in ctx.temps:
        if inside(root, t):
            raise Refusal(f"the managed root {root} is inside the temporary directory {t}; worktrees there are lost "
                          "or forgotten. Set SPLICE87_WORKTREE_ROOT to a durable folder.")
    target = root / a.name
    if os.path.lexists(target):
        raise Refusal(f"{target} already exists")
    branch = a.branch or a.name
    if git(ctx.repo, "check-ref-format", "--branch", branch)[0]:
        raise Refusal(f"{branch!r} is not a valid branch name")
    if git(ctx.repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0:
        raise Refusal(f"branch {branch} already exists; allocate makes a new branch")
    base = a.base or (ctx.upstream if ctx.upstream_ok else "HEAD")
    root.mkdir(parents=True, exist_ok=True)
    rc, _, err = git(ctx.repo, "worktree", "add", "-b", branch, str(target), base)
    if rc:
        raise Refusal(f"git worktree add failed: {err}")
    rc, private, _ = git(target, "rev-parse", "--absolute-git-dir")
    record = dict(owner_record(), branch=branch, base=base, path=str(target))
    if rc == 0:
        (Path(private.strip()) / OWNER_FILE).write_text(json.dumps(record, indent=2) + "\n")
    print(f"allocated {target} on new branch {branch} from {base}")
    print(f"close out with: python3 tools/worktrees.py retire {target}  (dry run; add --apply)")
    return 0


def parser():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".", help="any checkout of the repository (default: current directory)")
    common.add_argument("--upstream", default=DEFAULT_UPSTREAM, help="integration ref for ahead/cherry checks")
    common.add_argument("--min-age-hours", type=float, default=DEFAULT_MIN_AGE_HOURS,
                        help="anything modified more recently is ACTIVE")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("list", parents=[common])
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("retire", parents=[common])
    s.add_argument("paths", nargs="*")
    s.add_argument("--all-retireable", action="store_true")
    s.add_argument("--completed", action="store_true", help="consider explicitly completed managed worktrees only")
    s.add_argument("--bundle", action="append", default=[], help="verified bundle that preserves HEAD (repeatable)")
    s.add_argument("--apply", action="store_true", help="actually remove (default: dry run)")
    s.add_argument("--receipt", help="receipt path (default: <git-common-dir>/splice87-worktrees/receipts/)")
    s = sub.add_parser("complete", parents=[common])
    s.add_argument("path")
    completion = s.add_mutually_exclusive_group()
    completion.add_argument("--clear", action="store_true", help="clear a completion record before resuming work")
    completion.add_argument("--adopt", action="store_true", help="adopt an idle, clean legacy managed worktree")
    s = sub.add_parser("prune", parents=[common])
    s.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("allocate", parents=[common])
    s.add_argument("name")
    s.add_argument("--base", help="start point (default: the upstream ref, else HEAD)")
    s.add_argument("--branch", help="new branch name (default: NAME)")
    return p


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        ctx = Context(a.repo, a.upstream, a.min_age_hours, getattr(a, "bundle", ()))
        return {"list": cmd_list, "retire": cmd_retire, "complete": cmd_complete,
                "prune": cmd_prune, "allocate": cmd_allocate}[a.command](a, ctx)
    except Refusal as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
