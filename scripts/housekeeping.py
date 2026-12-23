#!/usr/bin/env python3
"""Studio housekeeping: one read-only audit, Adobe recent-file pruning, and a reversible quarantine.

Standard library only. It joins the existing tools and replaces none of them: production versions and closeout stay
with cleanup.py, caches and stale scratch with storage.py, superseded exports with retention.py, engineering
worktrees with tools/worktrees.py. See references/housekeeping.md.

  housekeeping.py audit [--json]                    free space, generically named Adobe projects, recent-file lists,
                                                    what is quarantined, and with --checkout DIR that repository's
                                                    worktrees by state (read-only)
  housekeeping.py recents [--app APP] [--generic] [--apply]
                                                    drop recent entries whose file is gone; --generic also drops
                                                    names that say nothing (scene.aep, Untitled Project.prproj).
                                                    Changes a preferences file only, never a project
  housekeeping.py quarantine PATH ... --reason TEXT [--to DIR] [--min-age-hours N] [--apply]
                                                    move to a dated folder on the same volume, with a manifest
  housekeeping.py restore MANIFEST [--apply]        put a quarantined set back

Everything is a preview without --apply. Exit codes: 0 ok, 2 refused or partly refused.

`recents --apply` refuses while the application runs (it rewrites its preferences when it quits, so an edit would be
lost) or when that cannot be checked, and keeps a backup next to the file. An entry on a volume that is not mounted is
kept: its file is not known to be gone. `quarantine` refuses symlinks, mount points, anything inside or containing a
production or a git checkout, open files, recent changes, and a destination on another volume.
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
sys.path.insert(0, str(HERE))
import storage  # noqa: E402
from splice_home import data_home  # noqa: E402

GENERIC = re.compile(r"(scene|comp|composition|project|test|temp|validate|new project|untitled( project)?)"
                     r"([ _-]*\d{1,8}|[ _-]+(?=[a-f]*\d)[0-9a-f]{8})?( - \d+)?\.(aep|prproj|psd|ai)", re.I)
APPS = {
    "after-effects": {"process": re.compile(r"After Effects( \d{4})?( \(Beta\))?"),
                      "prefs": "Library/Preferences/Adobe/After Effects/*/Adobe After Effects * Prefs.txt"},
    "premiere": {"process": re.compile(r"Adobe Premiere Pro( \d{4})?( \(Beta\))?"),
                 "prefs": "Documents/Adobe/Premiere Pro/*/Profile-*/Adobe Premiere Pro Prefs"},
}
AE_ENTRY = re.compile(rb'\t"MRU Project Path ID # (\d+), ([^"\r\n]+)" = ((?:[^\r\n]*\\(?:\r\n|\r|\n))*[^\r\n]*)(?:\r\n|\r|\n)')
AE_TOKEN = re.compile(rb'"([^"]*)"|([0-9A-Fa-f]+)')
PR_ENTRY = re.compile(rb"[ \t]*<BE\.Prefs\.MRU\.Document\.((?:[A-Za-z]+\.)?)(\d+)>([^<]*)"
                      rb"</BE\.Prefs\.MRU\.Document\.\1\2>(?:\r\n|\r|\n)?")
RAW = {"after-effects": re.compile(rb"MRU Project Path ID # \d"),          # every entry, however it is written
       "premiere": re.compile(rb"<BE\.Prefs\.MRU\.Document\.[^<>]*\d")}


class Refusal(Exception):
    pass


# ---------------------------------------------------------------- recent files

def ae_path(raw):
    """An After Effects string value: quoted ASCII runs, hexadecimal runs for other bytes, continued over lines.
    None when it cannot be read with certainty."""
    raw = re.sub(rb"\\(?:\r\n|\r|\n)[ \t]*", b"", raw).strip()
    out, at = b"", 0
    for m in AE_TOKEN.finditer(raw):
        if m.start() != at:
            return None
        at = m.end()
        if m[1] is not None:
            out += m[1]
        elif len(m[2]) % 2:
            return None
        else:
            out += bytes.fromhex(m[2].decode())
    try:
        return out.decode("utf-8") if out and at == len(raw) and b"\\" not in out else None
    except UnicodeDecodeError:
        return None


def entries(app, data):
    """{index: path or None} of the recent projects in a preferences file."""
    if app == "after-effects":
        return {int(m[1]): ae_path(m[3]) for m in AE_ENTRY.finditer(data) if m[2] == b"File Path"}
    out = {}
    for m in PR_ENTRY.finditer(data):
        if not m[1]:
            try:
                out[int(m[2])] = html.unescape(m[3].decode("utf-8")) or None
            except UnicodeDecodeError:
                out[int(m[2])] = None
    return out


def understood(app, data):
    """Every entry in the file is one the patterns read, and none is numbered twice."""
    rx, key = (AE_ENTRY, (1, 2)) if app == "after-effects" else (PR_ENTRY, (2, 1))
    seen = [(int(m[key[0]]), m[key[1]]) for m in rx.finditer(data)]
    return len(seen) == len(set(seen)) == len(RAW[app].findall(data))


def prune(app, data, drop):
    """`data` without the entries numbered in `drop`; the rest are renumbered from 0 in their old order."""
    rx, group = (AE_ENTRY, 1) if app == "after-effects" else (PR_ENTRY, 2)
    kept = sorted({int(m[group]) for m in rx.finditer(data)} - set(drop))
    renumber = {old: str(new).encode() for new, old in enumerate(kept)}

    def swap(m):
        n = int(m[group])
        if n not in renumber:
            return b""
        text, new = m[0], renumber[n]
        if app == "after-effects":
            a, b = m.span(1)
            return text[:a - m.start()] + new + text[b - m.start():]
        name = b"BE.Prefs.MRU.Document." + m[1]
        return text.replace(name + m[2] + b">", name + new + b">")
    return rx.sub(swap, data)


def verdict(path):
    """'missing', 'generic', 'offline' (its volume is not mounted), 'unreadable' or 'ok'."""
    if path is None:
        return "unreadable"
    p = Path(path)
    if not p.is_absolute():
        return "unreadable"
    try:
        for q in (p, Path(os.path.realpath(p))):          # a link may lead to a drive that is away
            if q.parts[1:2] == ("Volumes",) and len(q.parts) > 3 and not os.path.ismount(Path(*q.parts[:3])):
                return "offline"
        p.stat()
    except FileNotFoundError:
        return "missing"
    except (OSError, ValueError):
        return "unreadable"
    return "generic" if GENERIC.fullmatch(p.name) else "ok"


def running(app):
    """True, False, or None when the process list cannot be read."""
    try:
        r = subprocess.run(["ps", "-axo", "comm="], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode or not r.stdout.strip():
        return None
    return any(APPS[app]["process"].fullmatch(os.path.basename(line.strip())) for line in r.stdout.splitlines())


def recents(home, apps=None):
    rows = []
    for app in apps or APPS:
        live = running(app)
        for prefs in sorted(Path(home).glob(APPS[app]["prefs"])):
            found = entries(app, prefs.read_bytes())
            rows.append({"app": app, "prefs": str(prefs), "running": live,
                         "entries": [{"index": n, "path": p, "state": verdict(p)} for n, p in sorted(found.items())]})
    return rows


def write_synced(path, data, mode="wb"):
    with open(path, mode) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def prune_file(app, prefs, drop, expected):
    """Rewrite one preferences file; -> the backup path. `expected` is the {index: path} the decision was made on."""
    prefs = Path(prefs)
    if prefs.is_symlink():
        raise Refusal(f"{prefs} is a symlink")
    before = prefs.read_bytes()
    old = entries(app, before)
    if old != expected:
        raise Refusal(f"{prefs.name} changed since it was read; run it again")
    if not understood(app, before):
        raise Refusal(f"{prefs.name} holds entries in a form this tool does not know; nothing written")
    after = prune(app, before, drop)
    if [p for _, p in sorted(entries(app, after).items())] != [p for n, p in sorted(old.items()) if n not in drop]:
        raise Refusal(f"{prefs.name}: the pruned list does not read back as expected; nothing written")
    backup = prefs.with_name(f"{prefs.name}.bak-recents-{dt.datetime.now():%Y%m%d-%H%M%S-%f}")
    partial = prefs.with_name(f"{prefs.name}.{os.getpid()}.tmp")
    done = False
    try:
        write_synced(backup, before, "xb")
        write_synced(partial, after)
        for copy in (backup, partial):
            os.chmod(copy, prefs.stat().st_mode & 0o777)
        if running(app) is not False or prefs.read_bytes() != before:
            raise Refusal(f"{app} started, or its preferences changed, meanwhile; nothing written")
        done = True                                       # from here the backup may be the only old copy
        os.replace(partial, prefs)
    finally:
        partial.unlink(missing_ok=True)
        if not done:
            backup.unlink(missing_ok=True)
    return backup


def cmd_recents(a):
    states = {"missing", "generic"} if a.generic else {"missing"}
    code = 0
    for row in recents(a.home, [a.app] if a.app else None):
        drop = {e["index"] for e in row["entries"] if e["state"] in states}
        print(f"{row['app']}: {len(row['entries'])} recent, {len(drop)} to drop  ({row['prefs']})")
        for e in row["entries"]:
            print(f"  {'drop' if e['index'] in drop else 'keep'}  {e['state']:<10} {e['path']}")
        if not drop or not a.apply:
            continue
        if row["running"] is not False:
            why = "is running and rewrites this list when it quits" if row["running"] else "cannot be checked for running"
            print(f"  refused: {row['app']} {why}")
            code = 2
            continue
        try:
            print(f"  pruned; backup {prune_file(row['app'], row['prefs'], drop, {e['index']: e['path'] for e in row['entries']})}")
        except (Refusal, OSError) as e:
            print(f"  refused: {e}")
            code = 2
    if not a.apply:
        print("preview only; add --apply (with the application closed). Project files are never touched")
    return code


# ---------------------------------------------------------------- quarantine

def mount_of(path):
    p = Path(path).resolve()
    while not os.path.ismount(p):
        p = p.parent
    return p


def is_quarantine(folder):
    try:
        doc = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("kind") == "splice87/quarantine"


def refusal(path, min_age_hours, now=None):
    """Why `path` may not be quarantined, or None."""
    p = Path(path)
    if p.is_symlink() or not p.exists():
        return "missing or a symlink"
    if os.path.ismount(p) or p.resolve() in (Path.home().resolve(), data_home().resolve()):
        return "a mount point or a home folder"
    for parent in (p.resolve(), *p.resolve().parents):
        if (parent / ".film-editor").exists():
            return "inside a production: use cleanup.py or retention.py"
        if (parent / ".git").exists():
            return "inside a git checkout: use git or tools/worktrees.py"
        if is_quarantine(parent):
            return "already in a quarantine folder"
    newest, unreadable = p.lstat().st_mtime, []
    if p.is_dir():
        for folder, dirs, files in os.walk(p, onerror=unreadable.append):
            if {".film-editor", ".git"} & {*dirs, *files}:
                return "contains a production or a git checkout"
            for name in (*dirs, *files):
                q = Path(folder, name)
                if os.path.ismount(q):
                    return "contains a mount point"
                newest = max(newest, q.lstat().st_mtime)
    if unreadable:
        return "cannot be read completely"
    if (now or time.time()) - newest < min_age_hours * 3600:
        return f"changed in the last {min_age_hours:g} h"
    busy = storage.open_paths([p])
    if busy is None:
        return "open files cannot be checked"
    return "open in another program" if storage.open_inside(busy, p) else None


def write_json(path, doc):
    partial = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    partial.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    os.replace(partial, path)


def ledger():
    return data_home() / "quarantine.jsonl"


def quarantine(paths, reason, to=None, min_age_hours=24.0, apply=False):
    """-> (rows, manifest path or None). One volume at a time; the manifest is written before anything moves."""
    paths = [Path(os.path.abspath(p)) for p in paths]
    there = [p for p in paths if os.path.lexists(p)]
    ids = [(p.lstat().st_dev, p.lstat().st_ino) for p in there]      # "a" and "A" may be one folder
    above = [(q.stat().st_dev, q.stat().st_ino) for p in there for q in p.parents]
    if len(set(ids)) != len(ids) or set(ids) & set(above):
        raise Refusal("the paths repeat or contain each other")
    if len({dev for dev, _ in ids}) > 1:
        raise Refusal("the paths are on different volumes; quarantine one volume at a time")
    rows = [{"from": str(p), "why": refusal(p, min_age_hours)} for p in paths]
    good = [r for r in rows if not r["why"]]
    if not good or not apply:
        return rows, None
    source = Path(good[0]["from"])
    if to:
        base = Path(to).resolve()
    elif storage.is_internal(source):
        base = data_home().resolve() / "quarantine"
    else:
        base = mount_of(source) / "SPLICE87 Quarantine"
    if any(Path(r["from"]).resolve() in (base, *base.parents) for r in good):
        raise Refusal("the quarantine folder is inside a path to be moved")
    bucket = base / f"{dt.datetime.now():%Y%m%d-%H%M%S}-{os.getpid()}"
    bucket.mkdir(parents=True, exist_ok=False)
    if bucket.stat().st_dev != source.lstat().st_dev:
        bucket.rmdir()
        raise Refusal(f"{base} is on another volume")
    for n, r in enumerate(good):
        r.update(to=f"{n:03d}/{Path(r['from']).name}", state="planned")     # relative: the drive may be renamed
    manifest = bucket / "manifest.json"
    doc = {"kind": "splice87/quarantine", "schema": 1, "reason": reason,
           "at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "items": good}
    write_json(manifest, doc)
    ledger().parent.mkdir(parents=True, exist_ok=True)
    with ledger().open("a", encoding="utf-8") as f:
        f.write(json.dumps({"manifest": str(manifest), "at": doc["at"], "reason": reason}) + "\n")
    stopped = None
    for r in good:
        if stopped:
            r.update(state="failed", why=stopped)
            continue
        try:
            (bucket / r["to"]).parent.mkdir()
            os.rename(r["from"], bucket / r["to"])
            r["state"] = "quarantined"
        except OSError as e:
            r.update(state="failed", why=f"could not be moved: {e.strerror or e}")
        try:
            write_json(manifest, doc)
        except OSError as e:                              # what moved stays restorable: restore looks at the folder too
            stopped = f"not tried: the manifest could not be updated ({e.strerror or e})"
    return rows, manifest


def restore(manifest, apply=False):
    manifest = Path(manifest).resolve()
    doc = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("kind") != "splice87/quarantine":
        raise Refusal("not a quarantine manifest")
    rows = []
    for r in doc["items"]:
        src, dst = manifest.parent / r["to"], Path(r["from"])
        here = re.fullmatch(r"\d{3,}/[^/]+", r["to"]) and Path(r["to"]).name not in (".", "..")
        if not here or src.parent.resolve() != src.parent:
            why = "not in this quarantine folder"
        elif r["state"] != "quarantined" and not os.path.lexists(src):
            why = "already in place" if os.path.lexists(dst) else "gone from both places"
        elif not os.path.lexists(src):
            why = "the quarantined copy is gone"
        elif os.path.lexists(dst):
            why = "something else is at the original place"
        elif not dst.parent.is_dir():
            why = "the original folder is gone"
        else:
            why = None
            if apply:
                r["state"] = "restoring"                  # so an interruption is not read as a loss next time
                write_json(manifest, doc)
                try:
                    os.rename(src, dst)
                    r["state"] = "restored"
                except OSError as e:
                    r["state"], why = "quarantined", f"could not be moved: {e.strerror or e}"
                write_json(manifest, doc)
        rows.append({"to": str(dst), "why": why})
    return rows


def cmd_quarantine(a):
    rows, manifest = quarantine(a.paths, a.reason, a.to, a.min_age_hours, a.apply)
    for r in rows:
        print(f"{'refused' if r['why'] else 'moved' if manifest else 'would move'}  {r['from']}"
              + (f"  ({r['why']})" if r["why"] else ""))
    print(f"manifest: {manifest}\nNo space is freed until the quarantine folder is deleted, which is the director's decision"
          if manifest else "nothing moved" + ("" if a.apply else "; add --apply"))
    return 2 if any(r["why"] for r in rows) else 0


def cmd_restore(a):
    rows = restore(a.manifest, a.apply)
    for r in rows:
        print(f"{'kept' if r['why'] else 'restored' if a.apply else 'would restore'}  {r['to']}"
              + (f"  ({r['why']})" if r["why"] else ""))
    return 2 if any(r["why"] not in (None, "already in place") for r in rows) else 0


# ---------------------------------------------------------------- audit

def generic_projects(timeout=20):
    """Generically named Adobe projects from the Spotlight index, so no drive is walked. None: not available."""
    try:
        r = subprocess.run(["mdfind", "kMDItemFSName == '*.aep'c || kMDItemFSName == '*.prproj'c"],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode:
        return None
    return sorted(p for p in r.stdout.splitlines()
                  if GENERIC.fullmatch(os.path.basename(p)) and "Auto-Save" not in p)


def worktrees(checkout, timeout=60):
    """Counts by lifecycle state from tools/worktrees.py, or None."""
    if not checkout:
        return None
    try:
        r = subprocess.run([sys.executable, str(SKILL / "tools" / "worktrees.py"), "list", "--json", "--repo", str(checkout)],
                           capture_output=True, text=True, timeout=timeout)
        doc = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    counts = {}
    for row in doc if isinstance(doc, list) else doc.get("worktrees", []):
        state = str(row.get("state", "?")).split("(")[0]
        counts[state] = counts.get(state, 0) + 1
    return counts


def held():
    """Quarantine sets that still hold something."""
    out = []
    try:
        lines = ledger().read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            manifest = Path(json.loads(line)["manifest"])
            doc = json.loads(manifest.read_text(encoding="utf-8"))
            n = sum(os.path.lexists(manifest.parent / i["to"]) for i in doc["items"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if n:
            out.append({"manifest": json.loads(line)["manifest"], "items": n, "reason": doc.get("reason"), "at": doc.get("at")})
    return out


def audit(home, checkout=None):
    volumes = {}
    for v in [Path.home(), *sorted(Path("/Volumes").glob("*"))]:
        if v == Path.home() or os.path.ismount(v) and not v.is_symlink():
            volumes[str(v)] = round(storage.disk(v)["free_gb"], 1)
    return {"free_gb": volumes, "generic_projects": generic_projects(), "recents": recents(home),
            "worktrees": worktrees(checkout), "quarantine": held()}


def cmd_audit(a):
    rep = audit(a.home, a.checkout)
    if a.json:
        print(json.dumps(rep, indent=2))
        return 0
    for v, free in rep["free_gb"].items():
        print(f"free        {free:8.1f} GB  {v}")
    g = rep["generic_projects"]
    print("names       " + ("unknown (no Spotlight index)" if g is None else f"{len(g)} Adobe projects with a generic name"))
    folders = {}
    for p in g or []:
        folders[os.path.dirname(os.path.dirname(p))] = folders.get(os.path.dirname(os.path.dirname(p)), 0) + 1
    for f, n in sorted(folders.items(), key=lambda x: -x[1])[:8]:
        print(f"            {n:4d}  {f}")
    for r in rep["recents"]:
        c = [e["state"] for e in r["entries"]]
        print(f"recents     {r['app']}: {len(c)} entries, {c.count('missing')} missing, {c.count('generic')} generic"
              + (" (running)" if r["running"] else ""))
    if rep["worktrees"] is not None:
        print("worktrees   " + ", ".join(f"{k} {n}" for k, n in sorted(rep["worktrees"].items())))
    for q in rep["quarantine"]:
        print(f"quarantine  {q['items']} items since {q['at']}: {q['reason']}  ({q['manifest']})")
    print("read-only; next steps: references/housekeeping.md")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="housekeeping.py", description="Studio housekeeping (references/housekeeping.md)")
    ap.add_argument("--home", type=Path, default=Path.home(), help=argparse.SUPPRESS)
    ap.add_argument("--project", help="accepted from splice.py; housekeeping always covers every production")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("audit")
    s.add_argument("--json", action="store_true")
    s.add_argument("--checkout", type=Path, help="also count the worktrees of this git checkout")
    s = sub.add_parser("recents")
    s.add_argument("--app", choices=sorted(APPS))
    s.add_argument("--generic", action="store_true")
    s.add_argument("--apply", action="store_true")
    s = sub.add_parser("quarantine")
    s.add_argument("paths", nargs="+")
    s.add_argument("--reason", required=True)
    s.add_argument("--to", help="quarantine folder on the same volume")
    s.add_argument("--min-age-hours", type=float, default=24.0)
    s.add_argument("--apply", action="store_true")
    s = sub.add_parser("restore")
    s.add_argument("manifest")
    s.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        a.cmd, a.json, a.checkout = "audit", False, None
    try:
        return {"audit": cmd_audit, "recents": cmd_recents, "quarantine": cmd_quarantine, "restore": cmd_restore}[a.cmd](a)
    except (Refusal, OSError, ValueError, KeyError, TypeError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
