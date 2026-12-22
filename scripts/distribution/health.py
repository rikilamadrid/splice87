"""Alerts, connection checks and the data-retention promises made on the privacy page."""
from __future__ import annotations

import subprocess as sp
import time
from datetime import timedelta

from .core import Remote, Stop, Unreachable, clean, instant, iso, read

REMIND = 6 * 3600
WITHDRAWN = ("authorization must be renewed", "Account not linked")


def notify(title, message):
    try:
        sp.run(["/usr/bin/osascript", "-e", "on run argv", "-e",
                'display notification (item 2 of argv) with title (item 1 of argv) sound name "Basso"', "-e", "end run",
                title, clean(message)], check=False, timeout=15, capture_output=True)
    except (OSError, sp.SubprocessError):
        pass


def check(brand, book, connect, linked, *, alert=notify, force=False, every=3600, clock=time.time):
    """Identity, permissions and token age of each linked account. Reads only. One alert, then a reminder every six hours."""
    state = book.state("health") or {}
    for net, account in brand.accounts.items():
        old = state.get(net) or {}
        if not linked.get(net):
            state[net] = {"status": "not linked", "checked": clock(), "reason": "Account not linked"}
            continue
        if not force and old.get("status") == "ok" and clock() - old["checked"] < every:
            continue
        new = {"status": "ok", "reason": "", "fails": 0}
        try:
            remote = connect(net)
            info = remote.probe()
            new.update(account=remote.identity["label"], id=remote.identity["id"], **info)
            if info["missing"]:
                new.update(status="missing permission", reason="Missing permission: " + ", ".join(info["missing"]))
            elif info.get("days_left", 99) <= 10:
                new["reason"] = f"The login expires in {info['days_left']} days"
        except Stop as exc:
            new = {"status": "failing", "reason": clean(exc), "fails": old.get("fails", 0) + 1,
                   "passing": isinstance(exc, Unreachable) or (isinstance(exc, Remote) and exc.status >= 429)}
        new["checked"], new["alerted"] = clock(), old.get("alerted", 0)
        if new["reason"] and not (new.get("passing") and new["fails"] < 3) and clock() - new["alerted"] >= REMIND:
            alert(f"{brand.name}: {net} needs you", new["reason"])
            new["alerted"] = clock()
        state[net] = new
    book.state("health", state)
    return state


def clear_reports(brand, before=None):
    """Reports repeat platform figures, so each expires with the oldest account reading in it."""
    for f in (brand.folder / "reports").glob("*.json"):
        try:
            keep = before is not None and instant(read(f)["oldest_reading"]) >= before
        except (ValueError, KeyError, TypeError, AttributeError, Stop):
            keep = False
        if not keep:
            f.with_suffix(".md").unlink(missing_ok=True)
            f.unlink()


def expire(brand, book, at):
    """Cheap and local, so every command does it, even with the ten-minute check off."""
    book.prune(at)
    clear_reports(brand, at - timedelta(days=29))


def retention(brand, book, linked, at):
    """Account readings last 29 days. A post's readings go a week after it disappears; a platform's, five days after access ends."""
    expire(brand, book, at)
    state, removed = book.state("health") or {}, []

    def gone_for(key, gone, days):
        since = book.state(key)
        if not gone:
            if since:
                book.state(key, "")
        elif not since:
            book.state(key, iso(at))
        else:
            return at - instant(since) >= timedelta(days=days)
        return False
    for net in brand.accounts:
        reason = (state.get(net) or {}).get("reason", "")
        if gone_for("withdrawn:" + net, not linked.get(net) or any(x in reason for x in WITHDRAWN), 5) and book.forget(network=net):
            removed.append(net)
            clear_reports(brand)
    for net, r in ((book.state("accounts-last") or {}).get("result") or {}).items():
        for h in book.history():
            if h["network"] == net and "missing" in r and gone_for("gone:" + h["item"], h["item"] in r["missing"], 7) and book.forget(item=h["item"]):
                removed.append(h["item"])
                clear_reports(brand)
    if removed:
        book.event("studio", "Retention", {"removed": removed})
    return removed
