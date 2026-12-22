"""What a platform adapter must do. Add a platform by subclassing Adapter and registering it.

Reads always work. A write needs three things at once: the piece was armed by the publisher after every gate, no emergency
stop is on, and the account still has the pinned id. `hold` is the one exception: it only makes a scheduled video private.
"""
from __future__ import annotations

import time
from difflib import SequenceMatcher

from . import transport
from .core import Stop, compact

REGISTRY = {}


def register(cls):
    REGISTRY[cls.network] = cls
    return cls


def adapter(network):
    if network not in REGISTRY:
        raise Stop(f"No adapter for {network}")
    return REGISTRY[network]


class Adapter:
    network = code = label = ""
    formats = ()              # formats the official API can publish
    needs_hosting = False     # the platform fetches media from a public address
    not_offered = ()          # figures the platform's API does not give, said openly in reports

    def __init__(self, brand, store, *, request=transport.request, pause=time.sleep, blocked=lambda: None, count=lambda *_: None):
        self.brand, self.store, self.request, self.pause = brand, store, request, pause
        self.blocked, self.count = blocked, count
        self.armed, self.on_commit = None, None
        self.token = self.identity = None

    # ---- identity ----
    def connect(self):
        """Log in and read the account back. Refuses any account but the pinned one."""
        if not self.brand.accounts[self.network]["id"]:
            raise Stop(f"{self.label} is not linked for {self.brand.name}")
        self.token = self.access()
        self.confirm()
        return self

    def confirm(self):
        found = self.who()
        if str(found["id"]) != str(self.brand.accounts[self.network]["id"]):
            raise Stop(f"{self.label}: this login belongs to another account, not to {self.brand.name}")
        self.identity = found
        return found

    # ---- the only door out ----
    def call(self, endpoint, *, commit=False, hold=False, **kw):
        if kw.get("method", "GET") != "GET" and not hold:
            why = self.blocked()
            if why:
                raise Stop(why + ": write refused")
            if not self.armed:
                raise Stop("Write refused: no approved piece is being published")
        if commit and self.on_commit:
            self.on_commit()
        return self.request(endpoint, token=self.token, agent=self.brand.agent, **kw)

    # ---- to implement ----
    def access(self): raise NotImplementedError   # a fresh token
    def who(self): raise NotImplementedError   # {"id", "handle", "label", "facts"}
    def inventory(self): raise NotImplementedError   # (facts, posts)
    def quota(self, piece): raise NotImplementedError   # Stop when a post does not fit
    def publish(self, piece, media, urls, record, private=False, publish_at=None): raise NotImplementedError   # -> id
    def verify(self, piece, ident): raise NotImplementedError   # {"id", "url", "published"} read back
    def probe(self): raise NotImplementedError   # permissions and token age
    def insights(self, post, piece, at): raise NotImplementedError   # (values, gaps)
    def lint(self, piece): return []
    def scheduled(self, ident): raise Stop(f"{self.label} has no scheduled posts")
    def reschedule(self, piece, ident, at): raise Stop(f"{self.label} has no scheduled posts")
    def extras(self, piece, ident, media, done): return []              # cover, captions, playlist


def same_post(piece, post, strict=False):
    """Whether a post on the account carries this piece's copy."""
    mine, theirs = compact(piece["title"] if piece["network"] == "youtube" else piece["text"]), compact(post.get("title"))
    if not mine or not theirs:
        return False
    if mine == theirs:
        return True
    # A caption edited in the app after posting is still the same post; one that only opens the same way is not.
    return (not strict and piece["network"] != "youtube" and len(theirs) > 50 and theirs[:50] == mine[:50]
            and SequenceMatcher(None, mine, theirs, autojunk=False).ratio() >= 0.9)
