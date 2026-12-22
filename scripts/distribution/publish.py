"""The only path that writes to a platform.

Everything rests on one question: could the platform already hold the post? Before that point ("commit") a failed attempt is
released and retried with backoff inside its window. After it, the piece is never sent again by itself: the account is read
until the post is found, or a person decides.
"""
from __future__ import annotations

import subprocess as sp
import time
from datetime import timedelta
from zoneinfo import ZoneInfo

from . import approvals, content, control, core, health, hosting, ledger
from .adapters import adapter, same_post
from .core import Duplicate, Stop, clean, instant, iso

DRAFT, BLOCKED, APPROVED, SCHEDULED, PUBLISHING, STAGED, PUBLISHED, FAILED, PAUSED, MANUAL = STATUSES = (
    "Draft", "Blocked", "Approved", "Scheduled", "Publishing", "Waiting on YouTube", "Published", "Check the account", "Paused",
    "Post in the app")
PACIFIC = ZoneInfo("America/Los_Angeles")
LIMITS = {"uploads": 95, "units": 9500}     # just under YouTube's daily 100 uploads and 10,000 units


def jpeg(brand, path, digest, limit=None):
    """Instagram fetches only JPEG; YouTube caps covers at 2 MB."""
    if path.suffix.lower() in (".jpg", ".jpeg") and not (limit and path.stat().st_size > limit):
        return path, digest
    folder = brand.output / "derived"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{digest[:16]}.jpg"
    if not target.is_file():
        part = folder / f"{digest[:16]}.part.jpg"
        sp.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "88", str(path), "--out", str(part)], check=True, capture_output=True)
        part.rename(target)
    if limit and target.stat().st_size > limit:
        raise Stop("The cover is over 2 MB even as JPEG")
    return target, core.sha(target)


class Distributor:
    def __init__(self, brand, book, store, *, connector=None, clock=None, sleeper=time.sleep, host=None, alert=health.notify, derive=jpeg):
        self.brand, self.book, self.store = brand, book, store
        self.clock = clock or (lambda: core.now().astimezone(brand.tz))
        self.connector, self.sleep, self.alert, self.derive = connector or self.connect, sleeper, alert, derive
        self.host = host or hosting.Vercel(brand)

    def connect(self, network):
        return adapter(network)(self.brand, self.store, blocked=lambda: control.stopped(self.brand), count=self.count).connect()

    # ---------- reading ----------
    def status(self, p, *, latest=None, active=None, run_qc=False):
        info = approvals.inspect(self.brand, self.book, p, latest=latest, run_qc=run_qc)
        entry, when = self.book.entry(p["id"]), content.slot(self.brand, self.book, p)
        hold = control.paused(self.book, p, active)
        if entry and entry["state"] in ledger.DONE:
            state = PUBLISHED
        elif entry and entry["state"] == ledger.RECONCILE:
            state = FAILED
        elif entry:
            state = STAGED if p["format"] == "Video" and entry["remote"] else PUBLISHING
        elif info["problems"]:
            state = BLOCKED
        elif hold:
            state = PAUSED
        elif info["waiting"]:
            state = DRAFT
        elif when and control.launched(self.brand, self.book, p["collection"]):
            state = MANUAL if p["manual"] else SCHEDULED
        else:
            state = APPROVED
        if not entry and not when:
            info["waiting"].append("A publication date")
        return {"piece": p, "state": state, "info": info, "entry": entry, "slot": when, "hold": hold}

    def board(self, only=None, run_qc=False):
        latest, active = approvals.decisions(self.book), control.pauses(self.book)
        return [self.status(p, latest=latest, active=active, run_qc=run_qc) for p in content.pieces(self.brand, only)]

    # ---------- the scheduled run ----------
    def run(self, *, live=True):
        self.book.verify()
        at, log = self.clock(), []
        for s in self.board():
            try:
                result = self.step(s, at, live)
            except Stop as exc:
                result = {"status": "error", "note": clean(exc)}
            except OSError as exc:
                result = {"status": "error", "note": type(exc).__name__ + " while reading a file"}
            if result:
                log.append({"id": s["piece"]["id"], **result})
        summary = {"at": iso(at), "live": live, "items": log}
        self.book.state("last-run" if live else "last-rehearsal", summary)
        return summary

    def step(self, s, at, live):
        p, entry = s["piece"], s["entry"]
        if entry:
            if not live:
                return None
            return self.finish(p, entry, at) if s["state"] == PUBLISHED else self.follow(p, entry, at)
        if not s["slot"]:
            return None
        lead = timedelta(days=self.brand.publishing["video_lead_days"]) if p["format"] == "Video" and not p["manual"] else timedelta(0)
        late, missing = at - (s["slot"] - lead), s["info"]["problems"] + s["info"]["waiting"]
        if missing:
            if s["hold"] or not control.launched(self.brand, self.book, p["collection"]) or \
                    not -timedelta(days=1) <= late <= lead + timedelta(days=1):
                return None
            if live:
                self.once(f"not-ready:{p['id']}:{iso(s['slot'])}", f"{self.brand.name}: post not ready",
                          f"{p['id']} is due {s['slot']:%a %H:%M} and will not go out. {missing[0]}")
            return {"status": "not ready", "note": missing[0]}
        if late < timedelta(0):
            return None
        why = control.refusal(self.brand, self.book, p, at)
        if p["manual"]:
            return self.in_app(p, s, at, live) if not why else {"status": "held", "note": why}
        closed = at >= s["slot"] - timedelta(hours=1) if lead else late >= timedelta(minutes=self.brand.publishing["grace_minutes"])
        if closed:
            if s["hold"] or not control.launched(self.brand, self.book, p["collection"]):
                return None
            if live:
                control.pause(self.book, p["id"], "studio", "missed its time, give it a new date")
                self.alert(f"{self.brand.name}: post missed", p["id"] + " was not published in time. It is paused until it has a new date.")
            return {"status": "missed", "note": why or "This Mac was asleep, offline or without the media drive"}
        if why:
            return {"status": "held", "note": why}
        attempt = self.book.state("try:" + p["id"]) or {}
        if attempt.get("slot") != iso(s["slot"]):
            attempt = {"n": 0, "slot": iso(s["slot"])}
        if attempt["n"] > len(self.brand.publishing["retry_minutes"]):
            return {"status": "gave up", "note": attempt.get("reason", "")}
        if attempt.get("next") and instant(attempt["next"]) > at:
            return {"status": "waiting to retry", "note": f"{instant(attempt['next']).astimezone(self.brand.tz):%H:%M}"}
        day = s["slot"].date()
        sent = sum(1 for h in self.book.history() if h["network"] == p["network"] and self.day(h) == day)
        if sent >= self.brand.publishing["daily_cap"]:
            return {"status": "held", "note": "Daily limit reached"}
        if p["network"] == "youtube" and self.full():
            return {"status": "held", "note": "YouTube's daily quota is used up; it renews at midnight Pacific time"}
        if not live:
            return {"status": "would send", "note": f"{s['slot']:%a %d %b %H:%M}"}
        return self.send(s, attempt, at)

    def day(self, h):
        planned = self.book.state("staged:" + h["item"])
        return instant(h["published"] or planned or h["at"]).astimezone(self.brand.tz).date()

    def send(self, s, attempt, at):
        p, info, committed, hosted, remote = s["piece"], s["info"], [False], False, None
        try:
            remote = self.connector(p["network"])
            _, posts = remote.inventory()
            if p["format"] != "Story" and any(same_post(p, x) for x in posts):
                raise Duplicate("The account already has a post with this copy")
            remote.quota(p)
            media = dict(info["media"])
            if "cover" in media:
                media["cover"] = self.derive(self.brand, *media["cover"], 2_000_000 if p["network"] == "youtube" else None)
            for role in [r for r in media if r.startswith("image")]:
                media[role] = self.derive(self.brand, *media[role])
            primary = ["video"] if "video" in media else sorted(r for r in media if r.startswith("image"))
            hashes = {r: h for r, (_, h) in media.items()}
            self.recheck(p, info, at)
            urls = {}
            if remote.needs_hosting:
                hosted = True
                urls = self.host.deploy({r: v for r, v in media.items() if r != "captions"})
            for role in primary:
                if core.sha(media[role][0]) != hashes[role]:
                    raise Stop("The media changed while preparing")
            self.recheck(p, info, at)
            grant = {"id": p["id"], "seal": info["seal"], "files": hashes, "approved": True, "at": iso(at), "flags": p["flags"],
                     "receipt": " | ".join(f"{g}: {w}" for g, w in info["words"].items())}
            self.book.grant(grant)
            self.book.begin(p["id"], p["network"], info["seal"], hashes, primary, grant)
            self.book.state("sent:" + p["id"], p)

            def commit():
                committed[0] = True
                self.book.mark(p["id"], "commit", {"at": iso()})
            remote.confirm()
            remote.armed, remote.on_commit = p["id"], commit
            staged = s["slot"] if p["format"] == "Video" else None
            ident = remote.publish(p, media, urls, lambda step, value: self.book.mark(p["id"], step, value), publish_at=staged)
        except Exception as exc:                                      # noqa: BLE001  any failure must be classified, never lost
            return self.failed(p, attempt, at, exc, committed[0])
        finally:
            if remote:
                remote.armed = remote.on_commit = None
            if hosted:
                self.clear()
        control.success(self.book, p["network"])
        if staged:
            self.book.state("staged:" + p["id"], iso(staged))
            self.extras(p, at, remote)
            if control.refusal(self.brand, self.book, p, at):          # a stop that arrived while it was uploading
                return self.follow(p, self.book.entry(p["id"]), at)
            return {"status": "uploaded privately", "note": f"YouTube publishes it {staged:%a %d %b %H:%M}"}
        for wait in (0, 15, 45, 90):
            if wait:
                self.sleep(wait)
            try:
                result = remote.verify(p, ident)
            except Stop:
                continue
            self.book.mark(p["id"], ledger.VERIFY, result)
            self.extras(p, at, remote)
            return {"status": "published", "url": result["url"]}
        return {"status": "sent", "note": "The platform has not confirmed it yet; it will be read again"}

    def recheck(self, p, info, at):
        """Read everything again right before sending: a decision may have changed while files were prepared."""
        self.book.verify()
        fresh = content.piece(self.brand, p["id"])
        again = approvals.inspect(self.brand, self.book, fresh)
        if again["problems"] or again["waiting"] or again["seal"] != info["seal"]:
            raise Stop("The piece changed after it was approved")
        why = control.refusal(self.brand, self.book, fresh, at)
        if why:
            raise Stop(why)

    def failed(self, p, attempt, at, exc, committed):
        reason = clean(exc if isinstance(exc, Stop) else type(exc).__name__)
        if committed:
            entry = self.book.entry(p["id"])
            if not entry["remote"]:
                self.book.mark(p["id"], "error", reason)
            control.failure(self.brand, self.book, p["network"], reason, at, trip=True)
            self.alert(f"{self.brand.name}: check a post", p["id"] + " may or may not be live. It will not be sent again.")
            return {"status": "check the account", "note": reason}
        self.book.release(p["id"], reason)
        if isinstance(exc, Duplicate):
            control.pause(self.book, p["id"], "studio", reason)
            self.alert(f"{self.brand.name}: duplicate avoided", f"{p['id']}: {reason}")
            return {"status": "held", "note": reason}
        n, waits = attempt["n"], self.brand.publishing["retry_minutes"]
        after = iso(at + timedelta(minutes=waits[n])) if n < len(waits) else None
        self.book.state("try:" + p["id"], {"n": n + 1, "slot": attempt["slot"], "next": after, "reason": reason})
        self.book.event(p["id"], "Attempt failed", {"n": n + 1, "reason": reason, "next": after})
        opened = control.failure(self.brand, self.book, p["network"], reason, at)
        if opened or not after:
            self.alert(f"{self.brand.name}: {p['network']} needs attention", f"{p['id']}: {reason}")
        return {"status": "will retry" if after else "gave up", "note": reason}

    # ---------- after sending ----------
    def committed(self, ident):
        steps = [e["step"] for e in self.book.trail(ident) if e["step"] in (ledger.BEGIN, "commit")]
        return bool(steps) and steps[-1] == "commit"

    def sent(self, p):
        """The piece exactly as it was sent, even if its manifest changed later."""
        old = self.book.state("sent:" + p["id"])
        return old if old and "network" in old and "flags" in old else p

    def follow(self, p, entry, at):
        """Finish what a crash, a restart or a slow platform left open. Never uploads."""
        if entry["state"] == ledger.SENDING and not entry["remote"] and not self.committed(p["id"]):
            self.book.release(p["id"], "Interrupted before anything was sent")
            return {"status": "released", "note": "An interrupted attempt never reached the platform; it can be tried again"}
        remote, row = self.connector(p["network"]), self.sent(p)
        if entry["remote"]:
            if row["format"] == "Video":
                waiting = self.staged(p, row, entry, remote, at)
                if waiting:
                    return waiting
            try:
                result = remote.verify(row, entry["remote"])
            except Stop as exc:
                if at - instant(self.book.state("staged:" + p["id"]) or entry["at"]) > timedelta(hours=2):
                    self.once("unverified:" + p["id"], f"{self.brand.name}: post not confirmed", p["id"] + " does not read back as approved.")
                return {"status": "not confirmed", "note": clean(exc)}
            self.book.mark(p["id"], ledger.VERIFY, result)
            return {"status": "published", "url": result["url"]}
        hit = self.find(remote, row)
        if hit and not hit["public"]:
            self.book.mark(p["id"], "remote", hit["id"])
            return {"status": "found", "note": "The upload is on the account, still private"}
        if hit:
            self.book.mark(p["id"], ledger.VERIFY, {k: hit[k] for k in ("id", "url", "published")} | {"via": "found on the account"})
            control.success(self.book, p["network"])
            return {"status": "published", "url": hit["url"], "note": "found on the account"}
        if entry["state"] != ledger.RECONCILE:
            self.book.mark(p["id"], "error", "Interrupted while publishing")
        return {"status": "check the account", "note": f"Not found there. A person decides with: release {p['id']}"}

    def staged(self, p, row, entry, remote, at):
        """A video already on YouTube publishes itself at its time. Pull it back whenever publishing is no longer allowed."""
        now = remote.scheduled(entry["remote"])
        if now["public"]:
            return None
        slot = content.slot(self.brand, self.book, p)
        hold = control.stopped(self.brand) or control.paused(self.book, p) or \
            (None if control.launched(self.brand, self.book, p["collection"]) else "Publishing is off") or \
            approvals.withdrawn(self.brand, self.book, row)
        uncleared = row["item"]["music"]["mode"] == "third-party" and not self.book.state("copyright:" + p["id"])
        if not hold and uncleared and slot and slot - at <= timedelta(hours=self.brand.publishing["copyright_hold_hours"]):
            hold = "Copyright has not been cleared"
        if hold:
            if now["at"]:
                try:
                    remote.reschedule(row, entry["remote"], None)
                except Stop:
                    self.alert(f"{self.brand.name}: COULD NOT HOLD a video", f"{p['id']} still publishes at its time. Make it private in YouTube Studio now.")
                    raise
                self.book.event(p["id"], "Hold", {"why": hold})
                self.alert(f"{self.brand.name}: video held", f"{p['id']} is private with no date. {hold}")
            return {"status": "held private", "note": hold}
        if slot and slot > at and (not now["at"] or instant(now["at"]) != slot):
            remote.armed = p["id"]
            try:
                remote.reschedule(row, entry["remote"], slot)
            finally:
                remote.armed = None
            self.book.event(p["id"], "Schedule on platform", {"at": iso(slot)})
            self.book.state("staged:" + p["id"], iso(slot))
        elif not now["at"]:
            return {"status": "private", "note": "Its time has passed: give it a new date"}
        note = f"publishes {slot:%a %d %b %H:%M}" if slot else "scheduled"
        return {"status": "waiting on YouTube", "note": note + (". Clear its copyright in YouTube Studio first" if uncleared else "")}

    def hold_all(self):
        """Used by a stop, pause or revoke: make every waiting video private now. Says which ones it could not reach."""
        done, lost = [], []
        for s in self.board():
            if s["state"] == STAGED:
                try:
                    r = self.follow(s["piece"], s["entry"], self.clock())
                    if r["status"] == "held private":
                        done.append(s["piece"]["id"])
                except Stop as exc:
                    lost.append(f"{s['piece']['id']}: {clean(exc)}")
        return done, lost

    def find(self, remote, row):
        if row["format"] == "Story":
            raise Stop("Stories are not listed on the account: check it in the app")
        _, posts = remote.inventory()
        begun = [e["at"] for e in self.book.trail(row["id"]) if e["step"] == ledger.BEGIN]
        since = instant(begun[-1]) - timedelta(minutes=10) if begun else None
        hits = [x for x in posts if (x["public"] or row["format"] == "Video") and same_post(row, x, strict=True) and (not since or instant(x["published"]) >= since)]
        if len(hits) > 1:
            raise Stop("Two posts match this copy: check the account")
        return hits[0] if hits else None

    def in_app(self, p, s, at, live):
        """Licensed in-app music and Story stickers cannot be sent by the API. A person posts; the studio finds and records it."""
        if live:
            self.once(f"app:{p['id']}:{iso(s['slot'])}", f"{self.brand.name}: post in the app", f"{p['id']} is due. {p['manual']}")
            if p["format"] != "Story":
                remote = self.connector(p["network"])
                _, posts = remote.inventory()
                hits = [x for x in posts if x["public"] and same_post(p, x, strict=True) and instant(x["published"]) >= s["slot"] - timedelta(hours=2)]
                if len(hits) == 1:
                    hashes = {r: h for r, (_, h) in s["info"]["media"].items()} or {"app": hits[0]["id"]}
                    grant = {"id": p["id"], "seal": s["info"]["seal"], "files": hashes, "approved": True, "at": iso(at), "flags": p["flags"],
                             "receipt": "Posted in the app"}
                    self.book.grant(grant)
                    self.book.begin(p["id"], p["network"], s["info"]["seal"], hashes, ["video"] if "video" in hashes else list(hashes), grant)
                    self.book.mark(p["id"], ledger.VERIFY, {k: hits[0][k] for k in ("id", "url", "published")} | {"via": "app"})
                    return {"status": "published", "url": hits[0]["url"], "note": "posted in the app"}
        return {"status": "post in the app", "note": p["manual"]}

    def release(self, ident, by, words):
        """A person's decision after a failure. Refused until an hour has passed and the account has no such post."""
        control.named(by, words)
        p, entry = content.piece(self.brand, ident), self.book.entry(ident)
        if not entry or entry["state"] != ledger.RECONCILE:
            raise Stop("Only a piece marked 'Check the account' can be released")
        if self.clock() - instant(entry["at"]) < timedelta(hours=1):
            raise Stop("Wait one hour after the failure, so that a slow post can appear")
        row = self.sent(p)
        if row["format"] != "Story":
            _, posts = self.connector(p["network"]).inventory()
            if any(same_post(row, x) for x in posts):
                raise Stop("The account has a matching post: it will be recorded, not sent again")
        self.book.release(ident, f"{by}: {words}")
        control.pause(self.book, ident, by, "released after a failure, give it a new date")

    def finish(self, p, entry, at):
        """Cover, captions and playlist are retried for a day. Their failure never touches the video."""
        if entry["state"] != ledger.VERIFIED or not entry["published"] or at - instant(entry["published"]) > timedelta(days=1):
            return None
        return self.extras(p, at)

    def extras(self, p, at, remote=None):
        if p["network"] != "youtube" or control.refusal(self.brand, self.book, p, at):
            return None
        row, entry, done = self.sent(p), self.book.entry(p["id"]), self.book.state("extras:" + p["id"]) or {}
        media, problems = approvals.media(self.brand, self.book, row["item"])
        wanted = [k for k in ("cover", "captions") if k in media] + (["playlist"] if row["playlist"] else [])
        if problems or not entry or not entry["remote"] or all(done.get(k) for k in wanted):
            return None
        remote = remote or self.connector("youtube")
        remote.armed = p["id"]
        try:
            if "cover" in media:
                media["cover"] = self.derive(self.brand, *media["cover"], 2_000_000)
            notes = remote.extras(row, entry["remote"], media, done)
        except Stop as exc:
            notes = [clean(exc)]
        finally:
            remote.armed = None
        self.book.state("extras:" + p["id"], done)
        return {"status": "extras pending", "note": "; ".join(notes)} if notes else None

    # ---------- limits ----------
    def quota_key(self):
        return "quota:youtube:" + self.clock().astimezone(PACIFIC).date().isoformat()

    def full(self):
        used = self.book.state(self.quota_key()) or {}
        return any(used.get(k, 0) >= top for k, top in LIMITS.items())

    def count(self, kind, units):
        used = self.book.state(self.quota_key()) or {"uploads": 0, "units": 0}
        used[kind] += units
        self.book.state(self.quota_key(), used)

    def clear(self):
        """Take the media off the public address again."""
        try:
            self.host.deploy()
        except Exception as exc:                                      # noqa: BLE001  the post itself is unaffected
            self.alert(f"{self.brand.name}: media may still be hosted", clean(exc))
            self.book.state("hosting-dirty", iso())
        else:
            if self.book.state("hosting-dirty"):
                self.book.state("hosting-dirty", "")

    def once(self, key, title, message):
        if not self.book.state("alerted:" + key):
            self.book.state("alerted:" + key, iso())
            self.alert(title, message)
