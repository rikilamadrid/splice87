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

from . import approvals, brand as brands, content, control, core, health, hosting, ledger
from .adapters import adapter, same_post
from .core import Duplicate, Gone, Stop, Withheld, clean, instant, iso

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
            state = STAGED if self.sent(p)["format"] == "Video" and entry["remote"] else PUBLISHING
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
        at, log, pieces = self.clock(), [], content.pieces(self.brand)
        known = {p["id"] for p in pieces}
        orphans = [self.sent({"id": h["item"], "network": h["network"], "format": ""}) for h in self.book.history()
                   if h["state"] not in ledger.DONE and h["item"] not in known] if live else []
        for p in pieces + orphans:                 # each one is read again at its turn: an earlier send may have taken minutes
            try:
                if p["id"] in known:
                    s = self.status(content.piece(self.brand, p["id"]))
                    result = self.step(s, self.clock(), live)
                else:                              # sent once, no longer in any manifest: still ours to finish or hold
                    s, result = {"piece": p}, self.follow(p, self.book.entry(p["id"]), self.clock())
            except Stop as exc:
                result = {"status": "error", "note": clean(exc)}
            except OSError as exc:
                result = {"status": "error", "note": type(exc).__name__ + " while reading a file"}
            if result:
                log.append({"id": p["id"], **result})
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
        closed = self.closed(p, s["slot"], at)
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

    def closed(self, p, slot, at):
        """Too late to send. A video needs an hour of processing and checks before its own time."""
        if p["format"] == "Video":
            return at >= slot - timedelta(hours=1)
        return at - slot >= timedelta(minutes=self.brand.publishing["grace_minutes"])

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
            self.recheck(p, s)
            urls = {}
            if remote.needs_hosting:
                hosted = True
                self.book.state("hosting-dirty", {"at": iso(), "pending": self.pending()})        # before: a crash here still gets cleaned up
                urls = self.host.deploy({r: v for r, v in media.items() if r != "captions"}, seen=self.hosted)
            for role in primary:
                if core.sha(media[role][0]) != hashes[role]:
                    raise Stop("The media changed while preparing")
            self.recheck(p, s)
            grant = {"id": p["id"], "seal": info["seal"], "files": hashes, "approved": True, "at": iso(at), "flags": p["flags"],
                     "receipt": " | ".join(f"{g}: {w}" for g, w in info["words"].items())}
            self.book.grant(grant)
            self.book.begin(p["id"], p["network"], info["seal"], hashes, primary, grant)
            self.book.state("sent:" + p["id"], p)
            self.book.state("bounds:" + p["id"], approvals.bounds(self.brand, self.book, p))

            def commit():
                self.recheck(p, s)                                     # the last moment: preparing may have taken minutes
                self.book.mark(p["id"], "commit", {"at": iso()})
                committed[0] = True
            remote.confirm()
            remote.armed, remote.on_commit = p["id"], commit
            staged = s["slot"] if p["format"] == "Video" else None
            uncleared = staged and self.uncleared(p)
            ident = remote.publish(p, media, urls, lambda step, value: self.book.mark(p["id"], step, value),
                                   private=bool(staged), publish_at=None if uncleared else staged)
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
            if uncleared:
                self.alert(f"{self.brand.name}: check copyright", f"{p['id']} is private on YouTube and has no date until its copyright is cleared.")
                return {"status": "uploaded privately", "note": "No date until its copyright is cleared"}
            if self.holding(p):                                        # a decision that arrived while it was uploading
                return self.follow(p, self.book.entry(p["id"]), self.clock())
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

    def recheck(self, p, s):
        """Read everything again right before sending: a decision, a date or a file may have changed meanwhile."""
        self.book.verify()
        if brands.load(self.brand.slug, self.brand.folder.parent.parent).config != self.brand.config:
            raise Withheld("The brand's settings changed: the next run uses them")
        fresh, at = content.piece(self.brand, p["id"]), self.clock()
        again = approvals.inspect(self.brand, self.book, fresh)
        if again["problems"] or again["waiting"] or again["seal"] != s["info"]["seal"]:
            raise Withheld("The piece changed after it was approved")
        if content.slot(self.brand, self.book, fresh) != s["slot"]:
            raise Withheld("Its date was changed")
        if self.closed(fresh, s["slot"], at):
            raise Withheld("Its time passed while it was being prepared")
        why = control.refusal(self.brand, self.book, fresh, at)
        if why:
            raise Withheld(why)

    def uncleared(self, p):
        return p["item"]["music"]["mode"] == "third-party" and not self.book.state("copyright:" + p["id"])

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
        if isinstance(exc, Withheld):
            return {"status": "held", "note": reason}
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

    def follow(self, p, entry, at, hold_only=False):
        """Finish what a crash, a restart or a slow platform left open. Never uploads. With hold_only it can never set a date."""
        if entry["state"] == ledger.SENDING and not entry["remote"] and not self.committed(p["id"]):
            self.book.release(p["id"], "Interrupted before anything was sent")
            return {"status": "released", "note": "An interrupted attempt never reached the platform; it can be tried again"}
        row = self.sent(p)
        if not row["format"]:
            raise Stop("There is no record of what was sent: check the account")
        remote = self.connector(row["network"])
        if not entry["remote"] and entry["state"] != ledger.RECONCILE:
            self.book.mark(p["id"], "error", "Interrupted while publishing")
            self.alert(f"{self.brand.name}: check a post", p["id"] + " may or may not be live. It will not be sent again.")
        if entry["remote"]:
            if row["format"] == "Video":
                waiting = self.staged(p, row, entry, remote, at, hold_only)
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
            return self.staged(p, row, self.book.entry(p["id"]), remote, at, hold_only) or {"status": "found", "note": "The upload is on the account"}
        if hit:
            self.book.mark(p["id"], ledger.VERIFY, {k: hit[k] for k in ("id", "url", "published")} | {"via": "found on the account"})
            control.success(self.book, p["network"])
            return {"status": "published", "url": hit["url"], "note": "found on the account"}
        return {"status": "check the account", "note": f"Not found there. A person decides with: release {p['id']}"}

    def holding(self, row):
        """Why an uploaded video may not become public by itself, or None. Needs the ledger only, never a manifest or a file."""
        return control.stopped(self.brand) or control.paused(self.book, row) or \
            (None if control.launched(self.brand, self.book, row["collection"]) else "Publishing is off") or \
            approvals.superseded(self.brand, self.book, row) or ("Copyright has not been cleared" if self.uncleared(row) else None)

    def staged(self, p, row, entry, remote, at, hold_only=False):
        """A video already on YouTube publishes itself at its time. Pull it back whenever publishing is no longer allowed."""
        now = remote.scheduled(entry["remote"])
        if now["public"]:
            return None
        slot, hold = content.slot(self.brand, self.book, row), self.holding(row)
        if hold:
            if now["at"]:
                self.unschedule(p, row, entry, remote)
                self.book.event(p["id"], "Hold", {"why": hold})
                self.alert(f"{self.brand.name}: video held", f"{p['id']} is private with no date. {hold}")
            elif slot and slot <= at:
                self.once(f"passed:{p['id']}:{iso(slot)}", f"{self.brand.name}: video not published", f"{p['id']} is still private and its time has passed. {hold}")
            return {"status": "held private", "note": hold}
        if hold_only:
            return {"status": "waiting on YouTube" if now["at"] else "private", "note": "Nothing holds it"}
        if slot and slot > at and (not now["at"] or instant(now["at"]) != slot):
            remote.armed = p["id"]
            try:
                remote.reschedule(row, entry["remote"], slot)
            finally:
                remote.armed = None
            hold = self.holding(row)                                    # a pause given while the date was being set
            if hold:
                self.unschedule(p, row, entry, remote)
                return {"status": "held private", "note": hold}
            self.book.event(p["id"], "Schedule on platform", {"at": iso(slot)})
            self.book.state("staged:" + p["id"], iso(slot))
        elif not now["at"]:
            self.once(f"passed:{p['id']}:{iso(slot) if slot else ''}", f"{self.brand.name}: video not published", f"{p['id']} is still private: give it a new date.")
            return {"status": "private", "note": "Its time has passed: give it a new date"}
        return {"status": "waiting on YouTube", "note": f"publishes {slot:%a %d %b %H:%M}" if slot else "scheduled"}

    def unschedule(self, p, row, entry, remote):
        try:
            remote.reschedule(row, entry["remote"], None)
        except Stop:
            self.alert(f"{self.brand.name}: COULD NOT HOLD a video", f"{p['id']} still publishes at its time. Make it private in YouTube Studio now.")
            raise

    def hold_all(self):
        """Used by a stop, pause, revoke or withdrawal: make every waiting video private now.

        Returns what was held, what could not be, and what the account says was deleted.

        It goes by the ledger, not by the manifests: what was sent is what must be held, whatever was imported since.
        """
        done, lost, gone = [], [], []
        for h in self.book.history():
            row = self.sent({"id": h["item"], "format": ""})
            if h["state"] in ledger.DONE or row["format"] not in ("Video", ""):
                continue
            if h["state"] == ledger.SENDING and not self.committed(h["item"]):
                continue                 # nothing has been uploaded, and a run in progress asks again before it uploads
            try:
                r = self.follow(row, h, self.clock(), hold_only=True) if row["format"] else {"status": "", "note": "no record of what was sent"}
                if r["status"] == "held private":
                    done.append(h["item"])
                elif r["status"] not in ("published", "waiting on YouTube", "private", "released"):
                    lost.append(f"{h['item']}: {r.get('note', r['status'])}")
            except Gone:
                gone.append(h["item"])   # said aloud, and kept in the ledger, so that the next hold looks again
            except (Stop, OSError) as exc:
                lost.append(f"{h['item']}: {clean(exc)}")
        return done, lost, gone

    def retire(self, ident, by, words):
        """Forget an upload that was replaced by a new cut. Only once it is private with no date; the new cut then starts afresh."""
        control.named(by, words)
        entry = self.book.entry(ident)
        if not entry or not entry["remote"] or entry["state"] in ledger.DONE:
            raise Stop("Only a video that waits on YouTube can be retired")
        try:
            now = self.connector("youtube").scheduled(entry["remote"])
        except Gone:
            now = {"public": False, "at": None}
        if now["public"] or now["at"]:
            raise Stop("It is public or still has a date. Pause it first, which makes it private")
        self.book.retire(ident, f"{by}: {words}")
        for key in ("staged:", "copyright:", "extras:", "sent:", "bounds:"):
            self.book.state(key + ident, "")
        control.pause(self.book, ident, by, "retired, give the new cut a date")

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

    def hosted(self, address):
        """Remember a deployment that carries media before anything else can fail."""
        self.book.state("hosting-dirty", {"at": iso(), "pending": [*self.pending(), address]})

    def pending(self):
        return list((self.book.state("hosting-dirty") or {}).get("pending", []))

    def clean_host(self):
        """Publish the pages alone, then remove every deployment that carried media. Each is forgotten only once it is gone."""
        self.host.deploy()
        left = self.pending()
        while left:
            self.host.discard(left[0])
            left.pop(0)
            self.book.state("hosting-dirty", {"at": iso(), "pending": left})
        self.book.state("hosting-dirty", "")

    def clear(self):
        try:
            self.clean_host()
        except Exception as exc:                                      # noqa: BLE001  the post itself is unaffected; the next run retries
            self.once("hosting:" + iso()[:10], f"{self.brand.name}: media may still be hosted", clean(exc))
            self.book.state("hosting-dirty", {"at": iso(), "pending": self.pending()})

    def once(self, key, title, message):
        if not self.book.state("alerted:" + key):
            self.book.state("alerted:" + key, iso())
            self.alert(title, message)
