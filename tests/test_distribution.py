"""Distribution Studio against simulated platforms. Nothing here touches a network, a Keychain or a launchd job.

These tests prove the engine's decisions. They do not prove that a live platform accepts the calls.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.parse as url
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from distribution import (adapters, analytics, approvals, brand as brands, cli, content, control, core, credentials, health, hosting,  # noqa: E402
                          instagram, ledger, legacy, link, onboarding, publish, schedule, transport, youtube)
from distribution.core import Remote, Stop, Unreachable, instant, iso  # noqa: E402

TZ = ZoneInfo("Europe/Madrid")
DISTRIBUTOR = publish.Distributor
CH = {"alpha": "UC" + "a" * 22, "beta": "UC" + "b" * 22}
IG = {"alpha": "17841400000000001", "beta": "17841400000000002"}
T0 = datetime(2027, 3, 1, 18, 0, tzinfo=TZ)


class Net:
    """Both platforms, at the level of HTTP requests, for one brand's accounts."""

    def __init__(self, slug, clock):
        self.slug, self.clock = slug, clock
        self.channel, self.handle, self.ig_id = CH[slug], slug, IG[slug]
        self.videos, self.posts, self.containers = {}, {}, {}
        self.writes, self.fail, self.lose, self.n = [], {}, set(), 0
        self.insights_ok, self.blank = True, set()                      # calls that answer 200 with nothing in it

    def request(self, endpoint, *, method="GET", token=None, data=None, form=None, file=None, headers=None, response_headers=False, agent=""):
        u = url.urlsplit(endpoint)
        q, path = {k: v[0] for k, v in url.parse_qs(u.query).items()}, u.path
        assert u.hostname in transport.HOSTS, u.hostname
        if method != "GET" and "token" not in path:
            self.writes.append((method, path))
        for key, errors in self.fail.items():
            if key in f"{method} {path}" and errors:
                raise errors.pop(0)
        out = self.google(method, path, q, data, form, file) if "google" in u.hostname else self.meta(method, path, q, form)
        return (out, {"Location": "https://www.googleapis.com/upload/youtube/v3/videos?session=1"}) if response_headers else out

    def google(self, method, path, q, data, form, file):
        now = self.clock()
        for v in self.videos.values():
            if v["status"].get("publishAt") and instant(v["status"]["publishAt"]) <= now:
                v["snippet"]["publishedAt"] = v["status"].pop("publishAt")
                v["status"]["privacyStatus"] = "public"
        if method == "GET" and path.rsplit("/", 1)[-1] in self.blank:
            return {"items": []} if "empty" in self.blank else {}
        if path.endswith("/token"):
            return {"access_token": "at", "refresh_token": "rt", "scope": " ".join(youtube.SCOPES.values())}
        if path.endswith("/channels"):
            return {"items": [{"id": self.channel, "snippet": {"title": self.slug, "customUrl": "@" + self.handle},
                               "statistics": {"subscriberCount": "10", "videoCount": str(len(self.videos))},
                               "contentDetails": {"relatedPlaylists": {"uploads": "UU"}}}]}
        if path.endswith("/playlistItems"):
            return {"items": [{"contentDetails": {"videoId": i}} for i in self.videos]}
        if path == "/upload/youtube/v3/videos" and method == "POST":
            self.pending = data
            return {}
        if path == "/upload/youtube/v3/videos":
            self.n += 1
            ident = f"video{self.n:06}"
            self.videos[ident] = {"id": ident, "snippet": dict(self.pending["snippet"], channelId=self.channel, publishedAt=iso(now)),
                                  "status": dict(self.pending["status"], uploadStatus="processed"), "statistics": {"viewCount": "5"}}
            if "yt" in self.lose:
                raise Unreachable("www.googleapis.com: no answer that can be trusted")
            return {"id": ident}
        if path.endswith("/videos") and method == "PUT":
            v = self.videos[data["id"]]
            v["status"] = dict(data["status"], uploadStatus="processed")
            return {"id": data["id"], "status": v["status"]}
        if path.endswith("/videos"):
            return {"items": [self.videos[i] for i in q["id"].split(",") if i in self.videos]}
        if path.endswith("/thumbnails/set"):
            return {"items": [{}]}
        if path.endswith("/reports"):
            if not self.insights_ok:
                raise Remote("youtubeanalytics.googleapis.com", 403)
            if "dimensions" in q:
                return {}
            return {"columnHeaders": [{"name": n} for n in ("views", "averageViewPercentage", "likes", "shares", "subscribersGained")],
                    "rows": [[100, 61.5, 4, 2, 1]]}
        raise AssertionError((method, path))

    def meta(self, method, path, q, form):
        leaf = path.rsplit("/", 1)[-1]
        if leaf == "me":
            return {"user_id": self.ig_id, "username": self.handle, "account_type": "BUSINESS", "followers_count": 9, "media_count": len(self.posts)}
        if leaf == "content_publishing_limit":
            return {"data": [{"quota_usage": 0, "config": {"quota_total": 100}}]}
        if leaf == "media_publish":
            self.n += 1
            ident = str(900000 + self.n)
            kind = {"REELS": ("VIDEO", "REELS"), "CAROUSEL": ("CAROUSEL_ALBUM", "FEED"), "STORIES": ("VIDEO", "STORY")}
            c = self.containers[form["creation_id"]]
            mt, mp = kind.get(c.get("media_type"), ("IMAGE", "FEED"))
            self.posts[ident] = {"id": ident, "username": self.handle, "caption": c.get("caption", ""), "media_type": mt, "media_product_type": mp,
                                 "permalink": f"https://www.instagram.com/p/x{ident}/", "timestamp": iso(self.clock())}
            if "ig" in self.lose:
                raise Unreachable("graph.instagram.com: no answer that can be trusted")
            return {"id": ident}
        if leaf == "media" and method == "POST":
            self.n += 1
            self.containers[str(self.n)] = form
            return {"id": str(self.n)}
        if leaf == "media":
            return {"data": list(self.posts.values())}
        if leaf == "insights":
            if not self.insights_ok:
                raise Remote("graph.instagram.com", 500)
            return {"data": [{"name": m, "values": [{"value": 50}]} for m in q["metric"].split(",")]}
        if leaf in self.containers:
            return {"status_code": "FINISHED"}
        if leaf in self.posts:
            return self.posts[leaf]
        raise AssertionError((method, path))


class Host:
    def __init__(self):
        self.live, self.calls, self.discarded, self.fail = {}, 0, [], 0

    def discard(self, address):
        if self.fail:
            self.fail -= 1
            raise Stop("vercel remove failed")
        self.discarded.append(address)

    def deploy(self, media=None, seen=lambda address: None):
        self.calls += 1
        if media:
            seen(f"https://x-{self.calls}.vercel.app")
        self.live = {r: f"https://x.vercel.app/{h}" for r, (_, h) in (media or {}).items()}
        return self.live


class Studio:
    """One brand with everything a person would have done by hand, on a clock the test moves."""

    def __init__(self, root, slug, clock, **options):
        self.slug, self.media = slug, root / f"media-{slug}"
        self.media.mkdir(exist_ok=True)
        self.brand = onboarding.create(slug, name=slug.title(), youtube=slug, instagram=slug, roots=[self.media], output=str(root / f"out-{slug}"),
                                       timezone="Europe/Madrid", slots=["18:00"], **options)
        self.book = ledger.Ledger(self.brand.ledger_path)
        self.store, self.clock, self.alerts, self.host = credentials.Memory(), clock, [], Host()
        self.net = Net(slug, clock)
        self.reopen()

    def reopen(self):
        """A restart: everything in memory is lost, only files survive."""
        self.book.close()
        self.brand = brands.load(self.slug)
        self.book = ledger.Ledger(self.brand.ledger_path)
        self.d = DISTRIBUTOR(self.brand, self.book, self.store, clock=self.clock, sleeper=lambda *_: None, host=self.host,
                                     alert=lambda *a: self.alerts.append(a), derive=lambda b, p, h, limit=None: (p, h), connector=self.connect)
        return self

    def connect(self, network):
        cls = {"youtube": youtube.YouTube, "instagram": instagram.Instagram}[network]
        return cls(self.brand, self.store, request=self.net.request, pause=lambda *_: None, count=self.d.count,
                   blocked=lambda: control.stopped(self.brand)).connect()

    def link(self):
        self.brand.pin("youtube", CH[self.slug])
        self.brand.pin("instagram", IG[self.slug])
        self.store.put("youtube", {"client_id": "x", "refresh_token": "rt", "scopes": list(youtube.SCOPES.values()), "channel": CH[self.slug]})
        self.store.put("instagram", {"token": "IGtoken", "id": IG[self.slug], "saved": 1e12})
        return self

    def collect(self, names=("one",), formats=None, music="original"):
        items = []
        for n in names:
            (self.media / f"{n}.mp4").write_bytes(f"{self.slug} {n}".encode())
            (self.media / f"{n}.jpg").write_bytes(f"cover {n}".encode())
            posts = {net: {"format": f, "title": f"The {n} film" if net == "youtube" else "", "text": "" if f == "Story" else f"A short film about {n}, made with care and sources.",
                           "flags": {"kids": False, "synthetic": False} if net == "youtube" else {}}
                     for net, f in (formats or {"youtube": "Short", "instagram": "Reel"}).items()}
            items.append({"id": n, "title": n.title(), "duration": 12, "media": {"video": f"{n}.mp4", "cover": f"{n}.jpg"},
                          "music": {"mode": music, "track": "A track"}, "labels": {"opening": "question"}, "posts": posts,
                          "facts": {"status": "sourced", "open": [], "sources": [{"url": "https://doi.org/1", "cite": "Doe 2020", "citable": True}]}})
        content.bring(self.brand, self.book, {"schema": content.SCHEMA, "id": "c001", "title": "One", "items": items})
        return self

    def qc(self):
        """What verify_export.py and the review gate would have recorded."""
        gate = self.media / ".film-editor" / "review-gate"
        gate.mkdir(parents=True, exist_ok=True)
        for v in self.media.glob("*.mp4"):
            digest = core.sha(v)
            (gate / f"{digest[:12]}.final.json").write_text(json.dumps({"sha256": digest, "verdict": "PASS"}))
            for platform in ("reel", "youtube"):
                self.book.state(f"qc:{digest}:{platform}", {"verdict": "PASS", "fails": []})
        return self

    def approve(self):
        for x in content.collection(self.brand, "c001")["items"]:
            for gate in ("creative", "audio", "facts"):
                approvals.decide(self.brand, self.book, gate, x["id"], "Director", "approved")
        for p in content.pieces(self.brand):
            approvals.decide(self.brand, self.book, "metadata", p["id"], "Director", "approved")
        return self

    def dates(self, when=T0):
        for n, x in enumerate(content.collection(self.brand, "c001")["items"]):
            cli.place(self.book, x["id"], when + timedelta(days=n))
        return self

    def launch(self):
        control.launch(self.brand, self.book, "c001", "Director", "PUBLISH")
        return self

    def ready(self, **options):
        return self.link().collect(**options).qc().approve().dates().launch()

    def run(self):
        return {x["id"]: x for x in self.d.run()["items"]}

    def states(self):
        return {s["piece"]["id"]: s["state"] for s in self.d.board()}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ, {"FILM_EDITOR_HOME": str(self.root / "home")})
        env.start()
        self.addCleanup(env.stop)
        (self.root / "home").mkdir()
        self.now = T0
        clock = mock.patch.object(core, "now", lambda: self.now)        # the ledger and the studio share the simulated clock
        clock.start()
        self.addCleanup(clock.stop)
        self.opened = []
        self.addCleanup(lambda: [s.book.close() for s in self.opened])

    def studio(self, slug="alpha", **options):
        s = Studio(self.root, slug, lambda: self.now, **options)
        self.opened.append(s)
        return s

    def staged(self, **options):
        """A video uploaded privately two days early, with its date set."""
        self.now = T0 - timedelta(days=2)
        s = self.studio().ready(formats={"youtube": "Video"}, **options)
        s.run()
        return s

    def status_of(self, s, ident="video000001"):
        return s.net.videos[ident]["status"]

    def refuses(self, text, fn, *args, **kw):
        with self.assertRaises(Stop) as caught:
            fn(*args, **kw)
        self.assertIn(text, str(caught.exception))


class Onboarding(Base):
    def test_a_new_brand_starts_off_and_the_next_step_is_always_known(self):
        s = self.studio()
        steps = onboarding.steps(s.brand, s.book, s.store)
        self.assertFalse(any(x["done"] for x in steps))
        self.assertEqual({x["who"] for x in steps}, {"founder", "agent"})
        s.link().collect().qc().approve().dates()
        self.assertEqual(set(s.states().values()), {publish.APPROVED})
        self.assertFalse(control.launched(s.brand, s.book, "c001"))
        self.assertEqual({r["note"] for r in s.run().values()}, {"Publishing is off: the founder has not authorized this launch"})
        self.assertEqual(s.net.writes, [])

    def test_linking_is_not_permission_to_publish(self):
        s = self.studio()
        self.refuses("Link every account first", control.launch, s.brand, s.book, "c001", "Director", "yes")
        s.link().collect().dates()
        s.run()
        self.assertEqual(s.net.writes, [])

    def test_an_existing_brand_is_found_and_never_recreated(self):
        s = self.studio().link()
        before = (s.brand.folder / "brand.json").read_bytes()
        self.refuses("already exists", self.studio)
        self.assertEqual((s.brand.folder / "brand.json").read_bytes(), before)
        s.reopen()
        done = [x["what"] for x in onboarding.steps(s.brand, s.book, s.store) if x["done"]]
        self.assertEqual(len(done), 2)            # both accounts, nothing else

    def test_like_copies_policy_but_no_identity(self):
        a = self.studio(contact="hello@example.com", account="host-team", days=["mon", "thu"]).link()
        b = onboarding.create("beta", name="Beta", youtube="beta", roots=[self.root / "b"], output=str(self.root / "bo"), like="alpha")
        self.assertEqual(b.publishing, a.brand.publishing)
        self.assertEqual(b.config["hosting"]["contact"], "hello@example.com")
        self.assertEqual(b.accounts["youtube"]["id"], "")
        self.assertNotEqual(b.config["credentials"], a.brand.config["credentials"])
        self.assertNotEqual(b.config["hosting"]["project"], a.brand.config["hosting"]["project"])

    def test_the_template_and_a_typo(self):
        c = json.loads((ROOT / "assets/distribution/brand.template.json").read_text())
        self.assertEqual(brands.problems(c), [])
        c["approvals"]["audio"]["requird"] = False
        self.assertTrue(brands.problems(c))
        c = json.loads((ROOT / "assets/distribution/brand.template.json").read_text())
        c["approvals"]["audio"]["required"] = False
        self.assertIn("reason", brands.problems(c)[0])

    def test_identities_cannot_be_edited_and_policy_changes_end_the_launch(self):
        s = self.studio().ready()
        self.refuses("cannot be edited", onboarding.configure, s.brand, {"accounts.youtube.id": CH["beta"]})
        self.refuses("No such setting", onboarding.configure, s.brand, {"publishing.dayly_cap": 9})
        onboarding.configure(s.brand, {"approvals.audio.required": False, "approvals.audio.why": "No sound in this series"})
        s.reopen()
        self.assertFalse(control.launched(s.brand, s.book, "c001"))

    def test_pages_say_what_the_brand_does(self):
        s = self.studio()
        self.refuses("hosting.contact", hosting.pages, s.brand)
        s.brand.config["hosting"]["contact"] = "privacy@example.com"
        site = hosting.pages(s.brand)
        self.assertEqual(set(site), {"index", "privacy", "terms", "data-deletion"})
        for needle in ("YouTube API Services", "policies.google.com/privacy", "security.google.com/settings/security/permissions", "privacy@example.com", "29 days"):
            self.assertIn(needle, site["privacy"])
        self.assertIn("youtube.com/t/terms", site["terms"])
        self.assertFalse(any("$" in x for x in site.values()))
        only = onboarding.create("beta", name="Beta", instagram="beta", roots=[self.root / "b"], output=str(self.root / "bo"), timezone="UTC", contact="a@example.com")
        self.assertFalse(any("YouTube" in x or "Google" in x for x in hosting.pages(only).values()))
        self.assertFalse(onboarding.pages_live(s.brand, s.book))

    def test_hosting_refuses_another_account(self):
        s = self.studio(account="right-team", contact="a@example.com")
        ran = []
        v = hosting.Vercel(s.brand, run=lambda *c: ran.append(c) or "wrong-team")
        self.refuses("not right-team", v.deploy)
        self.assertEqual(ran, [("vercel", "whoami")])


class Isolation(Base):
    def test_no_two_brands_share_an_identity_or_a_folder(self):
        self.studio()
        for changes in ({"youtube": "ALPHA"}, {"instagram": "alpha"}, {"roots": [self.root / "media-alpha" / "sub"]}, {"output": str(self.root / "out-alpha")}):
            args = {"youtube": "beta", "instagram": "beta", "roots": [self.root / "b"], "output": str(self.root / "bo"), "timezone": "UTC", **changes}
            with self.subTest(changes):
                self.refuses("Brand isolation", onboarding.create, "beta", name="Beta", **args)
                self.assertFalse(brands.folder("beta").exists())

    def test_an_unreadable_neighbour_stops_everyone(self):
        self.studio()
        other = brands.folder("beta")
        other.mkdir(parents=True)
        (other / "brand.json").write_text("{")
        self.refuses("Cannot check isolation", brands.load, "alpha")

    def test_running_studios_outside_the_engine_are_protected(self):
        brands.protect("live", {"YouTube handle": "Alpha", "YouTube account": CH["alpha"]})
        self.refuses("existing studio", self.studio)

    def test_the_wrong_account_is_never_written_to(self):
        for wrong, value, mine in (("channel", CH["beta"], "youtube"), ("ig_id", IG["beta"], "instagram"), ("handle", "beta", "instagram")):
            with self.subTest(wrong):
                self.setUp()
                s = self.studio().ready()
                setattr(s.net, wrong, value)
                out = s.run()
                self.assertEqual([w for w in s.net.writes if ("youtube" in w[1]) == (mine == "youtube")], [])
                self.assertNotIn(mine, {h["network"] for h in s.book.history()})
                self.assertIn("another account", out["one-yt" if mine == "youtube" else "one-ig"]["note"])

    def test_the_account_changing_between_checks_stops_the_send(self):
        s = self.studio().ready(formats={"youtube": "Short"})
        real, seen = s.net.request, []

        def swap(endpoint, **kw):
            if "/channels" in endpoint:
                seen.append(1)
                if len(seen) > 2:
                    s.net.channel = CH["beta"]
            return real(endpoint, **kw)
        s.net.request = swap
        s.run()
        self.assertEqual(s.net.writes, [])

    def test_a_login_stored_for_another_account_is_refused(self):
        a, b = self.studio().link(), self.studio("beta").link()
        a.store.put("youtube", b.store.get("youtube"))
        self.refuses("made for another channel", a.connect, "youtube")
        a.store.put("instagram", b.store.get("instagram"))
        self.refuses("made for another account", a.connect, "instagram")

    def test_a_pinned_account_is_never_replaced(self):
        s = self.studio().link()
        self.refuses("already pinned", s.brand.pin, "youtube", CH["beta"])
        with mock.patch.object(link, "person"):
            self.refuses("not the account pinned", link.pin, s.brand, "youtube", {"id": CH["beta"], "handle": "beta", "label": "B"}, lambda _: "alpha")

    def test_one_brands_media_cannot_be_published_by_another(self):
        a, b = self.studio().ready(), self.studio("beta").link()
        doc = core.read(content.folder(a.brand) / "c001.json")
        doc["items"][0]["media"]["video"] = str(a.media / "one.mp4")
        self.refuses("outside", content.bring, b.brand, b.book, doc)
        a.run()
        self.assertEqual((len(a.net.videos), len(b.net.videos), b.book.history()), (1, 0, []))

    def test_there_is_no_default_brand(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["run"])
        self.refuses("Name the brand", brands.load, "../alpha")


class Approval(Base):
    def test_each_gate_blocks_alone_and_none_implies_another(self):
        s = self.studio().link().collect().qc().dates().launch()
        p = content.piece(s.brand, "one-yt")
        for gate in ("creative", "audio", "facts", "metadata"):
            waiting = approvals.inspect(s.brand, s.book, p)["waiting"]
            self.assertIn(approvals.GATES[gate], waiting)
            s.run()
            self.assertEqual(s.net.writes, [])
            approvals.decide(s.brand, s.book, gate, "one-yt" if gate == "metadata" else "one", "Director", "yes")
        self.assertEqual(approvals.inspect(s.brand, s.book, p)["waiting"], [])

    def test_measurements_cannot_be_approved_by_hand(self):
        s = self.studio().link().collect().approve().dates().launch()
        waiting = " ".join(approvals.inspect(s.brand, s.book, content.piece(s.brand, "one-yt"))["waiting"])
        self.assertIn("Technical QC has not run", waiting)
        self.assertIn("final review gate", waiting)
        self.refuses("Gate must be one of", approvals.decide, s.brand, s.book, "technical", "one", "Director", "yes")

    def test_a_changed_file_or_caption_reopens_its_approval(self):
        s = self.studio().ready()
        path = content.folder(s.brand) / "c001.json"
        doc = core.read(path)
        doc["items"][0]["posts"]["youtube"]["text"] += " More."
        core.save(path, doc)
        info = approvals.inspect(s.brand, s.book, content.piece(s.brand, "one-yt"))
        self.assertTrue(any("again" in x for x in info["waiting"]))
        (s.media / "one.mp4").write_bytes(b"another cut")
        s.run()
        self.assertEqual((s.net.writes, set(s.states().values())), ([], {publish.BLOCKED}))

    def test_each_platform_needs_its_own_quality_report(self):
        s = self.studio().link().collect()
        path = s.media / "one.mp4"

        def tool(verdict, code):
            def run(cmd, **_):
                if verdict:
                    (Path(cmd[6]) / "one.qa.json").write_text(json.dumps({"verdict": verdict, "results": []}))
                return subprocess.CompletedProcess(cmd, code, "", "boom")
            return mock.patch.object(approvals.sp, "run", run)
        for platform, verdict, code, want in (("reel", "PASS", 0, "PASS"), ("youtube", "", 1, "ERROR"), ("youtube", "PASS", 1, "ERROR"),
                                              ("youtube", "PASS with warnings", 0, "PASS with warnings")):
            with self.subTest((platform, verdict, code)), tool(verdict, code):
                self.assertEqual(approvals.technical(s.brand, s.book, path, core.sha(path), platform, run=True)["verdict"], want)

    def test_a_declared_frame_rate_counts_only_after_a_passing_final_gate(self):
        s = self.studio().link().collect()
        path = s.media / "one.mp4"
        digest, seen = core.sha(path), []
        folder = path.parent / ".film-editor" / "review-gate"
        folder.mkdir(parents=True, exist_ok=True)

        def run(cmd, **_):
            seen.append(cmd[9:])
            (Path(cmd[6]) / "one.qa.json").write_text(json.dumps({"verdict": "PASS", "results": []}))
            return subprocess.CompletedProcess(cmd, 0, "", "")
        want = ["--fps", "25", "--black-ok", "1-2"]
        for kind, verdict, sha, options in (("final", "REFUSED", digest, []), ("cut", "PASS", digest, []),
                                            ("final", "PASS", "0" * 64, []), ("final", "PASS", digest, want)):
            for old in folder.glob("*.json"):
                old.unlink()
            (folder / f"{digest[:12]}.{kind}.json").write_text(json.dumps(
                {"sha256": sha, "verdict": verdict, "declared": {"fps": 25, "black_ok": ["1-2"]}}))
            with self.subTest((kind, verdict, sha[:4])):
                self.assertEqual(approvals.declarations(s.brand, path, digest), options)
        with mock.patch.object(approvals.sp, "run", run):
            approvals.technical(s.brand, s.book, path, digest, "youtube", run=True)
        self.assertEqual(seen, [want])

    def test_open_questions_and_bad_copy_cannot_be_approved(self):
        s = self.studio().link().collect()
        path = content.folder(s.brand) / "c001.json"
        doc = core.read(path)
        doc["items"][0]["facts"] = {"status": "open", "open": ["Is the number right?"], "sources": []}
        doc["items"][0]["posts"]["youtube"]["text"] = "See /" + "Users/x/film TODO"
        core.save(path, doc)
        self.refuses("Is the number right?", approvals.decide, s.brand, s.book, "facts", "one", "Director", "yes")
        self.refuses("local path", approvals.decide, s.brand, s.book, "metadata", "one-yt", "Director", "yes")

    def test_a_withdrawn_approval_stops_the_post(self):
        s = self.studio().ready()
        approvals.withdraw(s.book, "creative", "one", "Director")
        s.run()
        self.assertEqual(s.net.writes, [])
        self.assertTrue(any("not ready" in a[0] for a in s.alerts))

    def test_launch_and_clear_stop_need_a_person(self):
        s = self.studio().link().collect()
        with mock.patch("sys.stdin", io.StringIO("PUBLISH ALPHA\n")), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["launch", "alpha", "c001"]), 2)
            self.assertEqual(cli.main(["clear-stop", "alpha"]), 2)
        self.assertIn("Terminal", err.getvalue())
        self.assertFalse(control.launched(s.brand, s.book, "c001"))


class Publishing(Base):
    def test_a_post_goes_out_once_and_is_read_back(self):
        s = self.studio().ready()
        out = s.run()
        self.assertEqual({r["status"] for r in out.values()}, {"published"})
        self.assertEqual(s.host.live, {})                               # hosted media was taken down
        self.now += timedelta(minutes=10)
        for _ in range(3):
            s.reopen().run()
        self.assertEqual((len(s.net.videos), len(s.net.posts)), (1, 1))
        self.assertEqual(set(s.states().values()), {publish.PUBLISHED})
        s.book.verify()

    def test_nothing_goes_before_its_time_and_rehearsal_writes_nothing(self):
        s = self.studio().ready()
        self.now = T0 - timedelta(minutes=1)
        self.assertEqual(s.run(), {})
        self.now = T0
        self.assertEqual({x["status"] for x in s.d.run(live=False)["items"]}, {"would send"})
        self.assertEqual((s.net.writes, s.book.history()), ([], []))

    def test_a_post_already_on_the_account_is_not_repeated(self):
        s = self.studio().ready(formats={"instagram": "Reel"})
        text = content.piece(s.brand, "one-ig")["text"]
        s.net.posts["5"] = {"id": "5", "username": "alpha", "caption": text, "media_type": "VIDEO", "media_product_type": "REELS",
                            "permalink": "https://www.instagram.com/p/x5/", "timestamp": iso(T0)}
        self.assertIn("already", s.run()["one-ig"]["note"])
        self.assertEqual((s.net.writes, s.states()["one-ig"]), ([], publish.PAUSED))

    def test_captions_that_only_open_the_same_way_are_different_posts(self):
        opening = "Every week we look at one small thing that nobody notices. "
        p = {"network": "instagram", "title": "", "text": opening + "Today, the way an octopus tastes with its arms."}
        self.assertTrue(adapters.same_post(p, {"title": p["text"] + " #sea"}))
        self.assertFalse(adapters.same_post(p, {"title": opening + "This time it is about bridges, wind and a very old photograph."}))

    def test_the_same_film_cannot_be_registered_twice(self):
        s = self.studio().ready(formats={"youtube": "Short"})
        s.run()
        grant = {"id": "copy", "seal": "s", "receipt": "x"}
        s.book.grant(grant)
        digest = core.sha(s.media / "one.mp4")
        with self.assertRaises(core.Duplicate):
            s.book.begin("copy", "youtube", "s", {"video": digest}, ["video"], grant)

    def test_failures_back_off_then_give_up_inside_the_window(self):
        s = self.studio().ready(formats={"instagram": "Reel"})
        s.net.fail["content_publishing_limit"] = [Remote("graph.instagram.com", 429)] * 9
        seen = []
        for minute in (0, 1, 5, 10, 20, 40, 60, 80):
            self.now = T0 + timedelta(minutes=minute)
            seen.append(s.reopen().run().get("one-ig", {}).get("status"))
        self.assertEqual(seen[:4], ["will retry", "waiting to retry", "will retry", "waiting to retry"])
        self.assertIn("held", seen)                                     # the third failure opens the breaker
        self.assertEqual(s.net.posts, {})
        self.assertTrue(s.alerts)

    def test_the_breaker_is_per_platform(self):
        s = self.studio().ready()
        control.failure(s.brand, s.book, "instagram", "down", T0, trip=True)
        out = s.run()
        self.assertEqual((out["one-ig"]["status"], out["one-yt"]["status"]), ("held", "published"))

    def test_a_used_up_quota_waits(self):
        s = self.studio().ready(formats={"youtube": "Short"})
        s.d.count("uploads", 95)
        self.assertIn("quota", s.run()["one-yt"]["note"])
        self.assertEqual(s.net.writes, [])

    def test_a_missed_window_is_not_sent_late(self):
        s = self.studio().ready()
        self.now = T0 + timedelta(minutes=91)
        self.assertEqual({r["status"] for r in s.run().values()}, {"missed"})
        self.assertEqual((s.net.writes, set(s.states().values())), ([], {publish.PAUSED}))
        self.assertTrue(s.alerts)

    def test_daily_cap(self):
        s = self.studio().link().collect(names=("one", "two", "three", "four"), formats={"youtube": "Short"}).qc().approve().launch()
        for x in ("one", "two", "three", "four"):
            cli.place(s.book, x, T0)
        out = s.run()
        self.assertEqual(sorted(r["status"] for r in out.values()), ["held", "published", "published", "published"])

    def test_expired_authorization_stops_and_alerts(self):
        s = self.studio().ready(formats={"youtube": "Short"})
        s.net.fail["/token"] = [Remote("oauth2.googleapis.com", 401)] * 9
        state = health.check(s.brand, s.book, s.connect, {"youtube": True}, alert=lambda *a: s.alerts.append(a), clock=lambda: 1e9)
        self.assertIn("authorization must be renewed", state["youtube"]["reason"])
        self.assertEqual(s.run()["one-yt"]["status"], "will retry")
        self.assertEqual((s.net.writes, len(s.alerts)), ([], 1))

    def test_in_app_music_is_left_to_a_person_and_found_afterwards(self):
        s = self.studio().ready(formats={"instagram": "Reel"}, music="in-app")
        self.assertEqual(s.run()["one-ig"]["status"], "post in the app")
        self.assertEqual(s.net.writes, [])
        s.net.posts["7"] = {"id": "7", "username": "alpha", "caption": content.piece(s.brand, "one-ig")["text"], "media_type": "VIDEO",
                            "media_product_type": "REELS", "permalink": "https://www.instagram.com/p/x7/", "timestamp": iso(T0 + timedelta(minutes=5))}
        self.now += timedelta(minutes=10)
        self.assertEqual(s.run()["one-ig"]["status"], "published")


class Recovery(Base):
    def test_a_lost_answer_is_looked_up_and_never_resent(self):
        for net, lose, fmt in (("youtube", "yt", "Short"), ("instagram", "ig", "Reel")):
            with self.subTest(net):
                self.setUp()
                s = self.studio().ready(formats={net: fmt})
                s.net.lose.add(lose)
                self.assertEqual(list(s.run().values())[0]["status"], "check the account")
                sent = len(s.net.writes)
                self.now += timedelta(minutes=10)
                self.assertEqual(list(s.reopen().run().values())[0]["note"], "found on the account")
                self.assertEqual((len(s.net.writes), len(s.net.videos) + len(s.net.posts)), (sent, 1))

    def test_a_restart_before_the_upload_frees_the_piece_and_after_it_does_not(self):
        for reached in (False, True):
            with self.subTest(reached=reached):
                self.setUp()
                s = self.studio().ready(formats={"youtube": "Short"})
                info = approvals.inspect(s.brand, s.book, content.piece(s.brand, "one-yt"))
                hashes = {r: h for r, (_, h) in info["media"].items()}
                grant = {"id": "one-yt", "seal": info["seal"], "receipt": "x"}
                s.book.grant(grant)
                s.book.begin("one-yt", "youtube", info["seal"], hashes, ["video"], grant)
                if reached:
                    s.book.mark("one-yt", "commit", {})
                out = s.reopen().run()["one-yt"]["status"]
                self.assertEqual(out, "check the account" if reached else "released")
                self.now += timedelta(minutes=10)
                s.reopen().run()
                self.assertEqual(len(s.net.videos), 0 if reached else 1)

    def test_an_interrupted_story_asks_for_a_person(self):
        s = self.studio().ready(formats={"instagram": "Story"})
        s.net.lose.add("ig")
        s.run()
        self.now += timedelta(hours=2)
        s.reopen().run()
        self.assertEqual(s.states()["one-ig"], publish.FAILED)
        self.assertTrue(s.alerts)
        s.d.release("one-ig", "Director", "Looked in the app, it is not there")

    def test_media_left_public_by_a_crash_is_cleaned_up(self):
        s = self.studio().ready(formats={"instagram": "Reel"})
        deploy = s.host.deploy

        def killed(media=None, **kw):
            deploy(media, **kw)
            raise KeyboardInterrupt
        s.host.deploy, s.d.clear = killed, lambda: None                # the process dies before any cleanup
        with self.assertRaises(KeyboardInterrupt):
            s.run()
        s.host.deploy = deploy
        s.reopen()
        self.assertTrue(s.book.state("hosting-dirty"))
        s.d.clear()
        self.assertEqual((s.host.live, s.book.state("hosting-dirty"), s.host.discarded), ({}, "", ["https://x-1.vercel.app"]))

    def test_a_failed_removal_is_retried_until_it_works(self):
        s = self.studio().ready(formats={"instagram": "Reel"})
        s.host.fail = 2
        s.run()
        self.assertEqual((s.host.live, s.host.discarded), ({}, []))
        s.d.clear()
        s.reopen()
        self.assertEqual(s.book.state("hosting-dirty")["pending"], ["https://x-1.vercel.app"])
        s.d.hosted("https://x-9.vercel.app")                           # another post's media, also waiting
        s.d.clear()
        self.assertEqual((s.host.discarded, s.book.state("hosting-dirty")), (["https://x-1.vercel.app", "https://x-9.vercel.app"], ""))

    def test_a_later_post_does_not_forget_an_earlier_removal(self):
        s = self.studio().link().collect(names=("one", "two"), formats={"instagram": "Reel"}).qc().approve().dates().launch()
        s.host.fail = 1
        s.run()
        self.now += timedelta(days=1)
        s.reopen().run()
        self.assertEqual(len(s.net.posts), 2)
        self.assertEqual(sorted(s.host.discarded), ["https://x-1.vercel.app", "https://x-3.vercel.app"])

    def test_the_deployment_that_carried_the_media_is_removed(self):
        s = self.studio().ready(formats={"instagram": "Reel"})
        s.run()
        self.assertEqual(s.host.discarded, ["https://x-1.vercel.app"])
        ran = []
        v = hosting.Vercel(s.brand, run=lambda *c: ran.append(c) or "")
        for address in ("", "alpha-delivery", "https://alpha-delivery.vercel.app", "https://other-abc.vercel.app"):
            v.discard(address)                                         # none of these may ever reach `vercel remove`
        self.assertEqual(ran, [])
        v.discard("https://alpha-delivery-abc123-team.vercel.app")
        self.assertEqual(ran, [("vercel", "remove", "alpha-delivery-abc123-team.vercel.app", "--safe", "--yes")])

    def test_only_a_person_releases_an_uncertain_post(self):
        s = self.studio().ready(formats={"youtube": "Short"})
        s.net.fail["PUT /upload"] = [Unreachable("x")]
        s.run()
        self.refuses("Wait one hour", s.d.release, "one-yt", "Director", "not there")
        self.now += timedelta(hours=2)
        self.refuses("Record who", s.d.release, "one-yt", "", "")
        s.d.release("one-yt", "Director", "Checked in Studio, it is not there")
        self.assertEqual(s.states()["one-yt"], publish.PAUSED)

    def test_an_altered_ledger_stops_the_studio(self):
        s = self.studio().ready()
        with s.book.db:
            s.book.db.execute("UPDATE events SET payload=replace(payload,'Director','Someone') WHERE step='Gate'")
        self.refuses("altered", s.d.run)
        self.assertEqual(s.net.writes, [])

    def test_one_run_at_a_time(self):
        s = self.studio()
        with cli.only_one(s.brand):
            with self.assertRaises(Stop):
                with cli.only_one(s.brand):
                    pass


class Stops(Base):
    def test_brand_and_global_stops(self):
        a, b = self.studio().ready(), self.studio("beta").ready()
        control.stop(a.brand.stop_file, "Director", "")
        a.run()
        self.assertEqual(a.net.writes, [])
        b.run()
        self.assertEqual(len(b.net.videos), 1)
        a.brand.stop_file.unlink()
        control.stop(control.global_file(), "Director", "")
        a.run()
        self.assertEqual(a.net.writes, [])

    def test_a_stop_in_the_middle_of_a_send_blocks_the_write(self):
        s = self.studio().ready(formats={"instagram": "Reel"})
        deploy = s.host.deploy

        def trip(media=None, **kw):
            control.stop(s.brand.stop_file, "Director", "")
            return deploy(media, **kw)
        s.host.deploy = trip
        s.run()
        self.assertEqual((s.net.writes, s.net.posts), ([], {}))

    def test_an_adapter_refuses_an_unapproved_write(self):
        s = self.studio().link()
        remote = s.connect("youtube")
        self.refuses("no approved piece", remote.call, youtube.API + "videos", method="POST", data={})

    def test_a_video_waiting_on_youtube_is_pulled_back(self):
        actions = {"stop": lambda s: control.stop(s.brand.stop_file, "D", ""), "pause": lambda s: control.pause(s.book, "all", "D"),
                   "revoke": lambda s: control.revoke(s.book, "c001", "D"), "withdraw": lambda s: approvals.withdraw(s.book, "creative", "one", "D")}
        for name, act in actions.items():
            with self.subTest(name):
                self.setUp()
                self.now = T0 - timedelta(days=2)
                s = self.studio().ready(formats={"youtube": "Video"})
                self.assertEqual(s.run()["one-yt"]["status"], "uploaded privately")
                video = next(iter(s.net.videos.values()))
                self.assertEqual(instant(video["status"]["publishAt"]), T0)
                act(s)
                self.assertEqual(s.d.hold_all(), (["one-yt"], [], []))
                self.now = T0 + timedelta(hours=1)
                s.run()
                self.assertEqual(s.net.videos["video000001"]["status"]["privacyStatus"], "private")

    def test_a_scheduled_video_publishes_itself_and_is_recorded(self):
        self.now = T0 - timedelta(days=2)
        s = self.studio().ready(formats={"youtube": "Video"})
        s.run()
        self.now = T0 - timedelta(days=1)
        self.assertEqual((s.run()["one-yt"]["status"], s.states()["one-yt"]), ("waiting on YouTube", publish.STAGED))
        self.now = T0 + timedelta(minutes=5)
        self.assertEqual(s.reopen().run()["one-yt"]["status"], "published")
        self.assertEqual(len(s.net.videos), 1)

    def test_uncleared_copyright_never_has_a_date_even_if_nothing_runs(self):
        s = self.staged(music="third-party")
        self.assertNotIn("publishAt", self.status_of(s))
        self.assertTrue(any("copyright" in a[0] for a in s.alerts))
        self.now = T0 - timedelta(hours=5)
        self.assertEqual(s.run()["one-yt"]["note"], "Copyright has not been cleared")
        s.book.state("copyright:one-yt", {"by": "Director"})
        self.assertEqual(s.run()["one-yt"]["status"], "waiting on YouTube")
        self.assertEqual(instant(self.status_of(s)["publishAt"]), T0)

    def test_a_stop_holds_what_was_sent_whatever_the_manifest_says_now(self):
        def reimport(s):
            content.bring(s.brand, s.book, content.draft(s.brand, s.media, "c002", "x") | {"id": "c002"})

        def forget(s):
            (content.folder(s.brand) / "c001.json").unlink()
        for name, act in (("collection file gone", forget), ("another collection", reimport)):
            with self.subTest(name):
                self.setUp()
                s = self.staged()
                act(s)
                control.stop(s.brand.stop_file, "D", "")
                self.assertEqual(s.d.hold_all(), (["one-yt"], [], []))
                self.assertNotIn("publishAt", self.status_of(s))

    def test_a_stop_finds_an_upload_whose_answer_was_lost(self):
        self.now = T0 - timedelta(days=2)
        s = self.studio().ready(formats={"youtube": "Video"})
        s.net.lose.add("yt")
        self.assertEqual(s.run()["one-yt"]["status"], "check the account")
        control.stop(s.brand.stop_file, "D", "")
        self.assertEqual(s.d.hold_all(), (["one-yt"], [], []))
        self.assertNotIn("publishAt", self.status_of(s))

    def test_importing_again_keeps_what_was_sent(self):
        s = self.staged()
        (s.media / "two.mp4").write_bytes(b"second film")
        doc = content.draft(s.brand, s.media, "c001", "One")
        doc["items"][0]["id"], doc["items"][1]["id"] = "one", "two"
        content.bring(s.brand, s.book, doc)
        self.assertEqual(content.piece(s.brand, "one-yt")["format"], "Video")
        doc = core.read(content.folder(s.brand) / "c001.json")
        doc["items"][0]["posts"]["youtube"]["format"] = "Short"
        self.refuses("already sent", content.bring, s.brand, s.book, doc)
        doc["items"] = doc["items"][1:]
        self.refuses("already sent", content.bring, s.brand, s.book, doc)

    def test_an_old_cut_never_goes_out_under_the_new_cuts_approval(self):
        s = self.staged()
        approvals.withdraw(s.book, "creative", "one", "D")
        s.d.hold_all()
        (s.media / "one.mp4").write_bytes(b"the corrected cut")
        content.bring(s.brand, s.book, core.read(content.folder(s.brand) / "c001.json"))
        s.qc().approve()
        self.assertIn("newer version", s.run()["one-yt"]["note"])
        self.assertNotIn("publishAt", self.status_of(s))
        # the way forward: let go of the old upload, delete it on YouTube, give the new cut a date
        s.d.retire("one-yt", "Director", "Replaced by the corrected cut")
        s.book.verify()
        control.resume(s.book, "one-yt", "D")
        self.assertIn("already has a post", s.run()["one-yt"]["note"])
        s.net.videos.clear()
        control.resume(s.book, "one-yt", "D")
        self.assertEqual(s.run()["one-yt"]["status"], "uploaded privately")

    def test_holding_can_never_set_a_date(self):
        s = self.staged(music="third-party")
        s.book.state("copyright:one-yt", {"by": "Director"})
        control.pause(s.book, "instagram", "D")                        # nothing to do with this video
        self.assertEqual(s.d.hold_all(), ([], [], []))
        self.assertNotIn("publishAt", self.status_of(s))

    def test_an_upload_deleted_on_youtube_is_not_a_dead_end(self):
        s = self.staged()
        s.net.videos.clear()
        control.pause(s.book, "all", "D")
        self.assertEqual(s.d.hold_all(), ([], [], ["one-yt"]))
        s.d.retire("one-yt", "Director", "Deleted in Studio")
        self.assertIsNone(s.book.entry("one-yt"))

    def test_a_platform_hiccup_is_not_taken_for_a_deleted_video(self):
        for blank in ({"videos"}, {"videos", "empty"}, {"videos", "playlistItems"}):
            with self.subTest(blank):
                self.setUp()
                s = self.staged()
                s.net.blank = blank
                control.stop(s.brand.stop_file, "D", "")
                done, lost, gone = s.d.hold_all()
                self.assertEqual((done, len(lost), gone), ([], 1, []))
                with self.assertRaises(Stop):
                    s.d.retire("one-yt", "Director", "It looks deleted")
                self.assertTrue(s.book.entry("one-yt"))
                s.net.blank = set()
                self.assertEqual(s.d.hold_all(), (["one-yt"], [], []))
                self.assertNotIn("publishAt", self.status_of(s))

    def test_decisions_that_race_with_a_run_win(self):
        def upload(s):                                                 # withdrawn while the file is being uploaded
            approvals.withdraw(s.book, "creative", "one", "D")

        def dating(s):                                                 # paused while the date is being set
            control.pause(s.book, "all", "D")
        for name, music, act in (("upload", "original", upload), ("dating", "third-party", dating)):
            with self.subTest(name):
                self.setUp()
                self.now = T0 - timedelta(days=2)
                s = self.studio().ready(formats={"youtube": "Video"}, music=music)
                if name == "dating":
                    s.run()
                    s.book.state("copyright:one-yt", {"by": "Director"})
                real, fired = s.net.request, []

                def request(endpoint, **kw):
                    out = real(endpoint, **kw)
                    if kw.get("method") == "PUT" and not fired:
                        fired.append(1)
                        act(s)
                    return out
                s.net.request = request
                self.assertEqual(s.run()["one-yt"]["status"], "held private")
                self.assertNotIn("publishAt", self.status_of(s))

    def test_a_private_video_whose_time_passes_is_announced_once(self):
        s = self.staged(music="third-party")
        s.alerts.clear()
        self.now = T0 + timedelta(minutes=10)
        s.run(), s.run()
        self.assertEqual([a[0] for a in s.alerts], ["Alpha: video not published"])

    def test_a_dated_video_cannot_be_retired(self):
        s = self.staged()
        self.refuses("still has a date", s.d.retire, "one-yt", "Director", "x")

    def test_a_reschedule_keeps_the_owners_other_settings(self):
        s = self.staged()
        self.status_of(s).update(embeddable=False, license="creativeCommon")
        control.pause(s.book, "all", "D")
        s.d.hold_all()
        self.assertEqual((self.status_of(s)["embeddable"], self.status_of(s)["license"]), (False, "creativeCommon"))

    def test_decisions_made_while_a_post_is_prepared_count(self):
        actions = {"pause": lambda s: control.pause(s.book, "instagram", "D"), "revoke": lambda s: control.revoke(s.book, "c001", "D"),
                   "withdraw": lambda s: approvals.withdraw(s.book, "creative", "one", "D"),
                   "move": lambda s: cli.place(s.book, "one", T0 + timedelta(days=7)),
                   "late": lambda s: setattr(self, "now", T0 + timedelta(hours=3))}
        for name, act in actions.items():
            with self.subTest(name):
                self.setUp()
                s = self.studio().ready(formats={"instagram": "Reel"})
                real = s.net.request

                def request(endpoint, **kw):
                    out = real(endpoint, **kw)
                    if "fields=status_code" in endpoint:                   # Instagram has just finished processing the container
                        act(s)
                    return out
                s.net.request = request
                self.assertEqual(s.run()["one-ig"]["status"], "held")
                self.assertEqual((s.net.posts, s.book.history(), control.breaker(s.book, "instagram")["fails"]), ({}, [], 0))

    def test_a_slow_first_post_does_not_send_the_second_late(self):
        s = self.studio().link().collect(names=("one", "two"), formats={"youtube": "Short"}).qc().approve().launch()
        for x in ("one", "two"):
            cli.place(s.book, x, T0)
        real = s.net.request

        def slow(endpoint, **kw):
            if kw.get("method") == "PUT":
                self.now += timedelta(hours=3)
            return real(endpoint, **kw)
        s.net.request = slow
        self.assertEqual(s.run()["two-yt"]["status"], "missed")
        self.assertEqual(len(s.net.videos), 1)

    def test_a_schedule_is_known_only_if_it_is_loaded_or_has_a_file(self):
        folder = self.root / "Library" / "LaunchAgents"
        folder.mkdir(parents=True)
        (folder / "com.example.off.plist").write_text("")
        ctl = lambda *a: 0 if a[-1].startswith("gui") and a[-1].count("/") == 1 or a[-1].endswith("com.example.on") else 1  # noqa: E731
        self.assertEqual([schedule.known("com.example." + n, ctl, self.root) for n in ("on", "off", "typo")], [True, True, False])

    def test_an_old_scheduler_and_the_new_one_never_run_together(self):
        s = self.studio()
        s.brand.config["legacy"] = {"ledger": "", "schedules": ["com.example.old"], "tip": ""}
        self.refuses("still loaded", schedule.clash, s.brand, lambda *a: 0)
        schedule.clash(s.brand, lambda *a: 1 if "old" in a[-1] else 0)
        self.refuses("Cannot read", schedule.clash, s.brand, lambda *a: 1)


class Time(Base):
    def test_clock_changes(self):
        s = self.studio()
        self.refuses("does not exist or happens twice", content.local, s.brand, datetime(2027, 3, 28).date(), "02:30")
        self.refuses("does not exist or happens twice", content.local, s.brand, datetime(2027, 10, 31).date(), "02:30")
        s.collect(names=("one", "two"))
        dates = [d for _, d in content.plan(s.brand, content.collection(s.brand, "c001"), "2027-03-27")]
        self.assertEqual([f"{d:%H:%M %z}" for d in dates], ["18:00 +0100", "18:00 +0200"])
        self.assertEqual((dates[1] - dates[0].astimezone(core.UTC)), timedelta(hours=23))


class Measuring(Base):
    def published(self):
        s = self.studio().ready()
        s.run()
        self.now = T0 + timedelta(hours=25)
        return s

    def test_an_analytics_failure_leaves_a_gap_and_retries_later(self):
        s = self.published()
        s.net.insights_ok = False
        self.assertEqual(analytics.checkpoints(s.brand, s.book, s.connect, self.now), [])
        self.assertEqual(s.book.samples(analytics.SOURCE), [])
        s.net.insights_ok = True
        self.assertEqual(analytics.checkpoints(s.brand, s.book, s.connect, self.now), [])
        self.now += timedelta(hours=3)
        self.assertEqual(len(analytics.checkpoints(s.brand, s.book, s.connect, self.now)), 2)
        self.now = T0 + timedelta(days=40)
        self.assertEqual(analytics.checkpoints(s.brand, s.book, s.connect, self.now), [])

    def test_the_report_separates_what_is_known(self):
        s = self.published()
        analytics.checkpoints(s.brand, s.book, s.connect, self.now)
        text = analytics.report(s.brand, s.book).read_text()
        for needle in ("### Measured", "### Not reported by the platform", "viewed versus swiped away", "### Hypotheses to test", "None yet"):
            self.assertIn(needle.lower(), text.lower())
        self.assertEqual(analytics.num(None), "not reported")

    def test_hypotheses_need_three_posts_on_each_side(self):
        rows = [{"hold": h, "views": None, "labels": {"opening": o}} for o, h in (("a", 70), ("a", 71), ("a", 72), ("b", 40), ("b", 41))]
        self.assertEqual(analytics.compare(rows), [])
        found = analytics.compare(rows + [{"hold": 42, "views": None, "labels": {"opening": "b"}}])
        self.assertEqual((found[0]["higher"], found[0]["n_lower"]), ("a", 3))

    def test_retention_matches_the_privacy_page(self):
        s = self.published()
        analytics.checkpoints(s.brand, s.book, s.connect, self.now)
        s.book.snapshot("youtube", [], {"subscribers": 1}, iso(self.now - timedelta(days=30)))
        linked = {"youtube": False, "instagram": True}
        health.retention(s.brand, s.book, linked, self.now)
        self.assertEqual(s.book.samples("cuenta"), [])
        self.now += timedelta(days=5)
        self.assertEqual(health.retention(s.brand, s.book, linked, self.now), ["youtube"])
        self.assertEqual({x["network"] for x in s.book.samples()}, {"instagram"})

    def test_reports_expire_with_the_oldest_reading_they_repeat(self):
        s = self.published()
        s.book.snapshot("youtube", [], {"subscribers": 1}, iso(self.now))
        first = self.now
        self.now += timedelta(days=20)
        f = analytics.report(s.brand, s.book)
        health.expire(s.brand, s.book, first + timedelta(days=28))
        self.assertTrue(f.exists())
        health.expire(s.brand, s.book, first + timedelta(days=30))
        self.assertEqual(list(f.parent.iterdir()), [])

    def test_revoked_access_is_recognised_as_both_platforms_say_it(self):
        s = self.studio().link()
        s.net.fail["/token"] = [Remote("oauth2.googleapis.com", 400)]
        self.refuses("authorization must be renewed", s.connect, "youtube")
        self.assertEqual(transport.meaning(400, b'{"error":{"code":190}}'), 401)
        self.assertEqual([transport.meaning(400, b) for b in (b"", b"x", b'{"error":{"code":100}}', b"[]")], [400] * 4)


class Migration(Base):
    def setUp(self):
        super().setUp()
        self.on = set()                                            # the old schedules loaded on this Mac
        for name, value in (("known", lambda n, *a, **k: n == "com.example.old"), ("loaded", lambda n, *a, **k: n in self.on)):
            p = mock.patch.object(schedule, name, value)
            p.start()
            self.addCleanup(p.stop)

    def old(self, open_item=False):
        """A studio in the format of the ones already running: same tables, same stored words."""
        folder = self.root / "old"
        folder.mkdir()
        book = ledger.Ledger(folder / "studio.sqlite")
        grant = {"id": "e01-yt", "seal": "s", "receipt": "x"}
        book.grant(grant)
        book.begin("e01-yt", "youtube", "s", {"video": "h"}, ["video"], grant)
        book.mark("e01-yt", "remote", "video000009")
        if not open_item:
            book.mark("e01-yt", "Verificar", {"id": "video000009", "url": "https://www.youtube.com/shorts/video000009", "published": iso(T0)})
        book.close()
        core.save(folder / "brand.json", {"brand": "Alpha", "channel": CH["alpha"], "handle": "alpha", "ig_id": IG["alpha"], "keychain": "com.example.alpha",
                                          "agent": "A/1", "language": "en", "category": "27", "vercel": "alpha-old", "consent": "x"})
        config = legacy.configure(legacy.profile(folder / "brand.json"), "alpha", name="Alpha", timezone="Europe/Madrid", roots=[str(self.root / "m")],
                                  output=str(self.root / "o"), slots=["18:00"], schedules=["com.example.old"], db=folder / "studio.sqlite")
        return folder / "studio.sqlite", config

    def test_history_moves_intact_publishing_stays_off_and_the_old_studio_is_untouched(self):
        db, config = self.old()
        before = db.read_bytes()
        self.assertEqual(legacy.plan(config, db)["blockers"], [])
        self.assertFalse(brands.folder("alpha").exists())
        legacy.apply(config, db)
        b = brands.load("alpha")
        with contextlib.closing(ledger.Ledger(b.ledger_path)) as book:
            book.verify()
            self.assertEqual(book.entry("e01-yt")["state"], ledger.VERIFIED)
            self.assertFalse(control.launched(b, book, "c001"))
        self.assertEqual(b.config["credentials"]["service"], "com.example.alpha")      # no new login
        self.assertEqual(db.read_bytes(), before)
        aside = legacy.rollback(b)
        self.assertTrue((aside / "studio.sqlite").is_file())
        self.assertEqual((brands.slugs(), db.read_bytes()), ([], before))

    def test_it_refuses_unfinished_posts_and_unnamed_schedules(self):
        db, config = self.old(open_item=True)
        config["legacy"]["schedules"] = []
        text = " ".join(legacy.plan(config, db)["blockers"])
        self.assertIn("Unfinished posts", text)
        self.assertIn("schedules", text)
        with self.assertRaises(Stop):
            legacy.apply(config, db)
        self.assertEqual(brands.slugs(), [])

    def test_a_mistyped_schedule_is_not_taken_for_one_that_is_off(self):
        db, config = self.old()
        config["legacy"]["schedules"] = ["com.example.odl"]
        self.refuses("no schedule called", legacy.apply, config, db)

    def test_the_old_schedule_must_be_off_before_copying(self):
        db, config = self.old()
        self.on.add("com.example.old")
        self.refuses("Unload the old schedule", legacy.apply, config, db)

    def test_a_post_made_in_the_old_studio_after_the_copy_stops_the_new_one(self):
        db, config = self.old()
        legacy.apply(config, db)
        b = brands.load("alpha")
        with contextlib.closing(ledger.Ledger(b.ledger_path)) as book:
            legacy.guard(b, book)
            with contextlib.closing(ledger.Ledger(db)) as old:
                grant = {"id": "e02-ig", "seal": "s", "receipt": "x"}
                old.grant(grant)
                old.begin("e02-ig", "instagram", "s", {"video": "h3"}, ["video"], grant)
            self.refuses("posted e02-ig after", legacy.guard, b, book)
            db.unlink()
            legacy.guard(b, book)
            self.refuses("not where it was", legacy.guard, b, book, strict=True)

    def test_a_refused_rollback_leaves_the_schedule_alone(self):
        db, config = self.old()
        legacy.apply(config, db)
        with contextlib.closing(ledger.Ledger(brands.load("alpha").ledger_path)) as book:
            grant = {"id": "e02-yt", "seal": "s", "receipt": "x"}
            book.grant(grant)
            book.begin("e02-yt", "youtube", "s", {"video": "h2"}, ["video"], grant)
        with mock.patch.object(schedule, "remove") as removed, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cli.main(["migrate", "alpha", "rollback"]), 2)
        removed.assert_not_called()

    def test_rollback_is_refused_after_the_new_engine_published(self):
        db, config = self.old()
        legacy.apply(config, db)
        b = brands.load("alpha")
        with contextlib.closing(ledger.Ledger(b.ledger_path)) as book:
            grant = {"id": "e02-yt", "seal": "s", "receipt": "x"}
            book.grant(grant)
            book.begin("e02-yt", "youtube", "s", {"video": "h2"}, ["video"], grant)
        self.refuses("already published", legacy.rollback, b)


class CommandLine(Base):
    """The commands the skill and the schedule really run, with simulated accounts behind them."""

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            got = cli.main([str(a) for a in args])
        self.assertEqual(got, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def wire(self, *studios):
        """Point the commands at each brand's simulated accounts, and at nothing real."""
        by = {s.brand.config["credentials"]["service"]: s for s in studios}
        slug = {s.slug: s for s in studios}

        def distributor(brand, book, store, **kw):
            s = slug[brand.slug]
            return DISTRIBUTOR(brand, book, store, clock=lambda: self.now, sleeper=lambda *_: None, host=s.host, alert=lambda *a: s.alerts.append(a),
                        derive=lambda b, p, h, limit=None: (p, h), connector=s.connect)
        for target, name, value in ((credentials, "Keychain", lambda service: by[service].store), (publish, "Distributor", distributor),
                                    (schedule, "launchctl", lambda *a: 1), (schedule, "loaded", lambda *a, **k: False),
                                    (health, "notify", lambda *a: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_from_nothing_to_a_draft_queue(self):
        media = self.root / "films"
        media.mkdir()
        (media / "First film.mp4").write_bytes(b"v")
        (media / "First film.jpg").write_bytes(b"c")
        self.cli("init", "alpha", "--name", "Alpha", "--youtube", "alpha", "--instagram", "alpha", "--root", media, "--output", self.root / "o",
                 "--timezone", "Europe/Madrid", "--slots", "18:00")
        self.assertIn("1 item(s) imported", self.cli("import-collection", "alpha", "--folder", media, "--id", "c001"))
        text = self.cli("check", "alpha", "-v")
        self.assertIn("Publishing: off", text)
        self.assertIn("Say where the music comes from", text)
        self.assertIn("draft", self.cli("calendar", "alpha", "c001", "--start", "2027-03-02"))
        self.assertIn("Saved", self.cli("calendar", "alpha", "c001", "--start", "2027-03-02", "--save"))
        self.assertIn("Tue 02 Mar 18:00", self.cli("check", "alpha"))
        self.assertIn("0 item(s)", self.cli("rehearse", "alpha"))

    def test_the_scheduled_run_publishes_then_measures(self):
        s = self.studio().ready()
        self.wire(s)
        self.assertIn("published", self.cli("run", "alpha"))
        self.now += timedelta(hours=25)
        self.assertIn("measured one-yt at 24h", self.cli("run", "alpha"))
        self.assertEqual((len(s.net.videos), len(s.net.posts)), (1, 1))
        self.assertIn("growth report", Path(self.cli("report", "alpha").strip()).read_text())

    def test_a_failing_run_is_not_silent(self):
        s = self.studio().ready()
        self.wire(s)
        with s.book.db:
            s.book.db.execute("UPDATE events SET item='x' WHERE n=1")
        seen = []
        with mock.patch.object(health, "notify", lambda *a: seen.append(a)):
            self.assertIn("altered", self.cli("run", "alpha", code=2))
        self.assertEqual(len(seen), 1)

    def test_stop_all_holds_every_brand_and_names_what_it_cannot_reach(self):
        self.now = T0 - timedelta(days=2)
        a, b = self.studio().ready(formats={"youtube": "Video"}), self.studio("beta").ready(formats={"youtube": "Video"})
        a.run(), b.run()
        self.wire(a, b)
        brands.protect("older", {"YouTube handle": "older"})
        b.net.fail["PUT /youtube/v3/videos"] = [Remote("www.googleapis.com", 500)] * 2
        text = self.cli("stop", "--all", code=1)
        self.assertIn("Made private on YouTube: one-yt", text)
        self.assertIn("COULD NOT HOLD", text)
        self.assertIn("older", text)
        self.assertNotIn("publishAt", a.net.videos["video000001"]["status"])
        self.now = T0 - timedelta(days=1)
        self.assertIn("error", self.cli("run", "beta"))             # still failing: said aloud
        self.assertTrue(any("COULD NOT HOLD" in x[0] for x in b.alerts))
        self.cli("run", "beta")                                    # and tried again
        self.assertNotIn("publishAt", b.net.videos["video000001"]["status"])

    def test_safety_commands_refuse_a_name_that_does_not_exist(self):
        s = self.studio().ready()
        self.wire(s)
        for args in (("pause", "alpha", "YouTube"), ("pause", "alpha", "one-yy"), ("revoke", "alpha", "C001"),
                     ("withdraw", "alpha", "creative", "one-yt", "--by", "D"), ("resume", "alpha", "all", "--by", "D", "--words", "go")):
            with self.subTest(args):
                self.cli(*args, code=2)
        self.cli("pause", "alpha", "youtube")
        self.assertEqual({x["id"] for x in s.d.run()["items"] if x["status"] == "published"}, {"one-ig"})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cli.main(["resume", "alpha", "youtube"])                 # nobody named

    def test_a_broken_neighbour_never_prevents_a_hold(self):
        a = self.staged()
        self.wire(a)
        other = brands.folder("beta")
        other.mkdir(parents=True)
        (other / "brand.json").write_text("{")
        self.cli("stop", "alpha")
        self.assertNotIn("publishAt", self.status_of(a))
        a.brand.stop_file.unlink()
        self.assertIn("Cannot check isolation", self.cli("run", "alpha", code=2))
        control.pause(a.book, "all", "D")
        self.cli("run", "alpha", code=2)
        self.assertNotIn("publishAt", self.status_of(a))

    def test_a_malformed_collection_file_never_prevents_a_hold(self):
        for act in (("pause", "alpha", "all"), ("pause", "alpha", "one-yt"), ("revoke", "alpha", "c001"), ("withdraw", "alpha", "creative", "one", "--by", "D")):
            for bad in ("{", '{"schema": "x"}', '{"schema": "splice87.distribution.collection/1", "id": "c001", "items": [1]}'):
                with self.subTest((act, bad)):
                    self.setUp()
                    s = self.staged()
                    self.wire(s)
                    (content.folder(s.brand) / "c001.json").write_text(bad)
                    self.cli(*act)
                    self.assertNotIn("publishAt", self.status_of(s))

    def test_a_refused_run_still_holds_but_never_schedules(self):
        for paused in (True, False):
            with self.subTest(paused=paused):
                self.setUp()
                s = self.staged()
                self.wire(s)
                if paused:
                    control.pause(s.book, "all", "D")
                before = dict(self.status_of(s))
                with mock.patch.object(legacy, "guard", side_effect=Stop("old schedule loaded")):
                    self.cli("run", "alpha", code=2)
                (self.assertNotIn if paused else self.assertIn)("publishAt", self.status_of(s))
                if not paused:
                    self.assertEqual(self.status_of(s), before)

    def test_new_approval_rules_hold_what_was_authorized_under_the_old_ones(self):
        s = self.staged()
        self.wire(s)
        self.assertIn("authorized again", self.cli("set", "alpha", "approvals.audio.required=false", "approvals.audio.why=silent series"))
        self.assertNotIn("publishAt", self.status_of(s))

    def test_settings_changed_while_a_post_is_prepared_stop_it(self):
        s = self.studio().ready(formats={"instagram": "Reel"})
        real = s.net.request

        def request(endpoint, **kw):
            out = real(endpoint, **kw)
            if "fields=status_code" in endpoint:
                onboarding.configure(brands.load("alpha"), {"approvals.audio.required": False, "approvals.audio.why": "x"})
            return out
        s.net.request = request
        self.assertEqual((s.run()["one-ig"]["status"], s.net.posts), ("held", {}))

    def test_a_second_run_leaves_the_first_alone(self):
        s = self.staged()
        self.wire(s)
        with cli.only_one(s.brand), mock.patch.object(cli, "hold") as held:
            self.assertIn("Another run", self.cli("run", "alpha", code=2))
        held.assert_not_called()

    def test_disconnect_keeps_the_login_while_a_video_cannot_be_held(self):
        s = self.staged()
        self.wire(s)
        s.net.fail["PUT /youtube/v3/videos"] = [Remote("www.googleapis.com", 500)]
        with mock.patch.object(cli, "confirm"):
            self.assertIn("login was kept", self.cli("disconnect", "alpha", "youtube", code=2))
        self.assertTrue(s.store.get("youtube"))

    def test_the_calendar_never_uses_a_time_already_past(self):
        s = self.studio().link().collect()
        self.wire(s)
        self.now = T0 + timedelta(minutes=20)
        self.assertIn("Tue 02 Mar 2027 18:00", self.cli("calendar", "alpha", "c001", "--start", "2027-03-01"))
        self.cli("move", "alpha", "one", "2027-03-01", "18:00", code=2)

    def test_disconnect_removes_the_login_and_readings_but_not_the_history(self):
        s = self.studio().ready()
        s.run()
        self.wire(s)
        with mock.patch.object(cli, "confirm"):
            self.cli("disconnect", "alpha", "youtube")
        self.assertIsNone(s.store.get("youtube"))
        self.assertTrue(s.store.get("instagram"))
        self.assertEqual(s.book.entry("one-yt")["state"], ledger.VERIFIED)
        self.assertFalse(control.launched(s.brand, s.book, "c001"))


class Secrets(Base):
    def test_errors_and_the_ledger_never_carry_a_credential(self):
        for secret in ("ya29.abc", "1//0abc", "EAAabc123", "GOCSPX-abc", "Bearer abc", "https://x/?access_token=abc&y=1"):
            self.assertNotIn("abc", core.clean(f"failed with {secret}"))
        s = self.studio().ready()
        s.run()
        dump = "\n".join(s.book.db.iterdump())
        for value in ("IGtoken", "refresh_token", '"rt"'):
            self.assertNotIn(value, dump)

    def test_only_official_hosts(self):
        for bad in ("https://example.com/x", "http://graph.facebook.com/x", "https://user:pw@" + "graph.facebook.com/x"):
            with self.assertRaises(Stop):
                transport.request(bad)

    def test_each_module_works_alone(self):
        """Adapters register on import, so any entry point must bring them in."""
        for name in ("content", "legacy", "publish", "hosting"):
            code = f"import distribution.{name}; from distribution.adapters import REGISTRY; print(sorted(REGISTRY))"
            out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT / "scripts")})
            self.assertEqual(out.returncode, 0, out.stderr)
            if name != "hosting":
                self.assertIn("youtube", out.stdout, name)

    def test_the_engine_names_no_brand(self):
        """The engine is shared: a brand, a handle or an account id in it would be a leak between brands."""
        for f in sorted((ROOT / "scripts/distribution").glob("*.py")):
            text = f.read_text()
            self.assertIsNone(core.re.search(r"UC[A-Za-z0-9_-]{22}\b|1784\d{10,}", text), f.name)


if __name__ == "__main__":
    unittest.main()
