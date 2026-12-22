"""Bring in a studio that already runs: look, plan, copy, undo. The old studio is only ever read.

Applying a plan copies the ledger and writes a configuration. Publishing stays off, the old Keychain service is kept (so no new
login), and nothing runs while the old schedule is loaded.
"""
from __future__ import annotations

import copy as copying
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from . import brand as brands
from . import content, core, ledger, schedule
from .core import Stop

PROFILE = {"brand", "channel", "handle", "ig_id", "keychain", "agent", "language", "category", "vercel", "consent"}


def snapshot(source, target):
    """A consistent copy of a ledger that may be in use. SQLite's own backup, from a read-only connection."""
    source = Path(source)
    if not source.is_file():
        raise Stop(f"No ledger at {source.name}")
    with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=10)) as a, closing(sqlite3.connect(target)) as b:
        a.backup(b)
    Path(target).chmod(0o600)


def facts(path):
    """Verify the chain and count what must survive."""
    with closing(ledger.Ledger(path)) as book:
        tip, states = book.verify(), {}
        for h in book.history():
            states[f"{h['network']} {h['state']}"] = states.get(f"{h['network']} {h['state']}", 0) + 1
        return {"tip": tip, "events": book.db.execute("SELECT count(*) FROM events").fetchone()[0], "posts": states,
                "permissions": len(book.grants()), "decisions": len(book.events("Gate")),
                "open": sorted(h["item"] for h in book.history() if h["state"] not in ledger.DONE)}


def inspect(db):
    with tempfile.TemporaryDirectory() as t:
        copy = Path(t) / "studio.sqlite"
        snapshot(db, copy)
        return facts(copy)


def profile(path):
    p = core.read(path)
    if not PROFILE <= set(p):
        raise Stop("Not a brand profile of an existing studio: missing " + ", ".join(sorted(PROFILE - set(p))))
    return p


def identity_of(p):
    return {"YouTube handle": p["handle"], "YouTube account": p["channel"], "Instagram handle": p["handle"], "Instagram account": p["ig_id"],
            "credential store": p["keychain"], "hosting project": p["vercel"]}


def configure(p, slug, *, name, timezone, roots, output, slots, contact="", account="", schedules=(), db=""):
    c = copying.deepcopy(brands.DEFAULTS)
    c.update(brand=slug, name=name, language=p["language"], timezone=timezone)
    c["accounts"] = {"youtube": {"handle": p["handle"], "id": p["channel"], "category": p["category"]},
                     "instagram": {"handle": p["handle"], "id": p["ig_id"]}}
    c["credentials"]["service"] = p["keychain"]
    c["content"] = {"roots": list(roots), "output": output}
    c["hosting"].update(project=p["vercel"], contact=contact, account=account)
    c["publishing"]["slots"] = sorted(set(slots))
    c["legacy"] = {"ledger": str(db), "schedules": list(schedules), "tip": ""}
    return c


def plan(config, db):
    """What would happen, and what stands in the way. Writes nothing."""
    found = inspect(db)
    blockers = list(brands.problems(config))
    if not blockers:
        try:
            brands.isolated(config)
        except Stop as exc:
            blockers.append(str(exc))
    if (brands.folder(config["brand"]) / "brand.json").exists():
        blockers.append("This brand already exists here")
    if found["open"]:
        blockers.append("Unfinished posts in the old studio: " + ", ".join(found["open"]) + ". Let it finish them first")
    if not config["legacy"]["schedules"]:
        blockers.append("Name the old studio's launchd schedules, so they can never run at the same time")
    for name in config["legacy"]["schedules"]:
        if not schedule.known(name):
            blockers.append(f"There is no schedule called {name} on this Mac: check the name")
    return {"ledger": found, "blockers": blockers}


def apply(config, db):
    p = plan(config, db)
    if p["blockers"]:
        raise Stop("Not migrated. " + p["blockers"][0])
    on = [name for name in config["legacy"]["schedules"] if schedule.loaded(name)]
    if on:
        raise Stop(f"Not migrated. Unload the old schedule {on[0]} first, so that nothing is posted while the history is copied")
    home = brands.folder(config["brand"])
    core.private_dir(home)
    target = home / "studio.sqlite"
    if target.exists():
        raise Stop("A ledger is already there")
    try:
        snapshot(db, target)
        copied = facts(target)
        if copied != p["ledger"]:
            raise Stop("The old studio changed while copying. Try again when it is idle")
        config["legacy"]["tip"] = copied["tip"]
        brands.Brand(config, home)
        with closing(ledger.Ledger(target)) as book:
            book.event("studio", "Migrated", {"events": copied["events"], "tip": copied["tip"]})
        core.save(home / "brand.json", config)
    except BaseException:
        for f in home.glob("studio.sqlite*"):
            f.unlink()
        raise
    return copied


def guard(b, book, ctl=schedule.launchctl, strict=False):
    """Before every run and launch of a migrated brand: the old schedule is off, and the old studio posted nothing since the copy."""
    schedule.clash(b, ctl)
    old = b.config["legacy"]
    source = Path(old["ledger"]) if old and old["ledger"] else None
    if not source or not source.is_file():
        if source and strict:
            raise Stop("The old studio's ledger is not where it was, so posts made there since the copy cannot be ruled out")
        return
    try:
        with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=10)) as db:
            unknown = [r[0] for r in db.execute("SELECT item FROM queue") if not book.entry(r[0])]
    except sqlite3.Error:
        raise Stop("The old studio's ledger cannot be read, so posts made there since the copy cannot be ruled out") from None
    if unknown:
        raise Stop(f"The old studio posted {unknown[0]} after its history was copied. Roll back and migrate again")


def reversible(b):
    """Refused once this engine has sent anything, because the old ledger would not know about it."""
    if not b.config["legacy"]:
        raise Stop(f"{b.name} was not migrated from another studio")
    with closing(ledger.Ledger(b.ledger_path)) as book:
        n = book.db.execute("SELECT max(n) FROM events WHERE step='Migrated'").fetchone()[0]
        if book.db.execute("SELECT count(*) FROM events WHERE n>? AND step=?", (n, ledger.BEGIN)).fetchone()[0]:
            raise Stop("This engine has already published for the brand. Going back would lose that history: review it with the founder")


def rollback(b):
    """Set the copy aside."""
    reversible(b)
    aside = core.private_dir(b.folder.parent.parent / "set-aside") / f"{b.slug}-{core.now():%Y%m%d-%H%M%S}"
    b.folder.rename(aside)
    return aside


def convert(doc, base=""):
    """Collection manifests of the existing studios, as this engine's manifest. Their piece ids are kept, so history still matches.

    Those studios write media paths relative to one shared folder, `base`; here every path is absolute.
    """
    c = _convert(doc)
    for x in c["items"]:
        x["media"] = {k: [str(Path(base) / f) for f in v] if isinstance(v, list) else str(Path(base) / v) for k, v in x["media"].items() if v}
    return c


def _convert(doc):
    if "episodes" in doc:
        return content.check({"schema": content.SCHEMA, "id": doc["id"], "title": doc["title"], "playlist": doc.get("playlist"),
                              "items": [_episode(e) for e in doc["episodes"]]})
    if "pieces" in doc:
        return content.check({"schema": content.SCHEMA, "id": doc["id"].lower(), "title": doc["title"], "playlist": None,
                              "items": [_piece(p) for p in doc["pieces"]]})
    raise Stop("Unknown manifest: expected episodes or pieces")


def _episode(e):
    posts = {}
    for net, c in e["copy"].items():
        flags = {k: v for k, v in c["flags"].items() if k in ("kids", "synthetic")}
        posts[net] = {"id": f"{e['id']}-{'yt' if net == 'youtube' else 'ig'}", "format": {"youtube": "Short", "instagram": "Reel"}[net],
                      "title": c.get("title", ""), "text": c["text"], "hashtags": c["hashtags"], "tags": c.get("tags", []), "cite": c["cite"], "flags": flags}
    s = e["science"]
    return {"id": e["id"], "title": e["title"], "duration": e.get("duration"), "labels": e.get("labels", {}), "posts": posts,
            "media": {"video": e["media"]["video"], "cover": e["media"]["cover"]},
            "sha256": {r: e["media"][r + "_sha256"] for r in ("video", "cover") if e["media"].get(r + "_sha256")},
            "facts": {"status": "sourced" if s["status"] == "sourced" else "open", "open": s["open"], "sources": s["sources"]}}


def _piece(p):
    fmt = {"Essay": "Video"}.get(p["format"], p["format"])
    c, m = p["copy"], {k: v for k, v in p["media"].items() if v and k in ("video", "cover", "captions", "images")}
    wait = [x["text"] for x in p.get("requires", [])]
    if p["rights"].get("status") != "cleared":
        wait.append(p["rights"].get("notes") or "Rights are not cleared")
    if re_token(c["text"]):
        wait.append("The copy has a link placeholder to fill in")
    return {"id": p["id"] + "-item", "title": c.get("label") or c.get("title", ""), "media": m,
            "music": {"mode": p["music"]["mode"], "track": p["music"].get("track") or ""},
            "facts": {"status": "open" if wait else "sourced", "open": wait, "sources": []},
            "posts": {p["platform"].lower(): {"id": p["id"], "format": fmt, "title": c.get("title", ""), "text": c["text"], "tags": c.get("tags", []),
                                              "alt": c.get("alt", []), "flags": {k: v for k, v in p["flags"].items() if type(v) is bool},
                                              "manual": "Story link sticker" if p.get("story_link") else ""}}}


def re_token(text):
    return "{essay_link}" in text or "{companions}" in text
