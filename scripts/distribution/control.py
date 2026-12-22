"""Every reason not to publish, in one place: emergency stops, launch authorization, pauses, circuit breakers.

Decisions are ledger events, so a restart loses nothing. The emergency stops are also plain files, which work even when a
ledger does not.
"""
from __future__ import annotations

from datetime import timedelta

from . import core
from .core import Stop, instant, iso


def global_file(root=None):
    return (root or core.home()) / "EMERGENCY-STOP"


def stopped(brand):
    if global_file(brand.folder.parent.parent).exists():
        return "The emergency stop for all brands is on"
    return f"{brand.name}'s emergency stop is on" if brand.stop_file.exists() else None


def stop(path, by, why):
    core.atomic(path, f"{iso()} {by} {why}\n")


def named(by, words):
    if not by.strip() or not words.strip():
        raise Stop("Record who decided and their own words")


# ---- launch: off until the founder turns it on, per collection, for this exact account and approval policy ----
def launch(brand, book, collection, by, words):
    named(by, words)
    missing = [n for n, a in brand.accounts.items() if not a["id"]]
    if missing:
        raise Stop("Link every account first: " + ", ".join(missing))
    book.event(collection, "Launch", {"on": True, "by": by, "words": words, "policy": brand.policy()})


def revoke(book, collection, by):
    book.event(collection, "Launch", {"on": False, "by": by, "words": ""})


def launched(brand, book, collection):
    last = [e for e in book.events("Launch") if e["item"] == collection][-1:]
    return bool(last and last[0]["on"] and last[0].get("policy") == brand.policy())


# ---- pauses: all, a platform, a collection, an item or a piece ----
def pause(book, scope, by, why=""):
    book.event(scope, "Pause", {"on": True, "by": by, "why": why})


def resume(book, scope, by):
    book.event(scope, "Pause", {"on": False, "by": by, "why": ""})


def pauses(book):
    state = {e["item"]: e for e in book.events("Pause")}
    return {k: e for k, e in state.items() if e["on"]}


def paused(book, p, active=None):
    active = pauses(book) if active is None else active
    for scope in ("all", p["network"], p["collection"], p["item"]["id"], p["id"]):
        if scope in active:
            return f"Paused ({scope})" + (f": {active[scope]['why']}" if active[scope].get("why") else "")
    return None


# ---- circuit breaker per platform ----
def breaker(book, network):
    return book.state("breaker:" + network) or {"fails": 0}


def failure(brand, book, network, reason, at, trip=False):
    b, rules = breaker(book, network), brand.publishing
    b = {"fails": b["fails"] + 1, "reason": reason, "at": iso(at), "until": b.get("until")}
    opened = trip or b["fails"] >= rules["breaker_failures"]
    if opened:
        b["until"] = iso(at + timedelta(hours=rules["breaker_hours"]))
    book.state("breaker:" + network, b)
    return opened


def success(book, network):
    book.state("breaker:" + network, {"fails": 0})


def refusal(brand, book, p, at, active=None):
    """The first reason this piece may not be sent now, or None."""
    why = stopped(brand)
    if why:
        return why
    if not launched(brand, book, p["collection"]):
        return "Publishing is off: the founder has not authorized this launch"
    why = paused(book, p, active)
    if why:
        return why
    b = breaker(book, p["network"])
    if b.get("until") and instant(b["until"]) > at:
        return f"Too many failures: waiting until {instant(b['until']).astimezone(brand.tz):%H:%M}. Last: {b.get('reason', '')}"
    return None
