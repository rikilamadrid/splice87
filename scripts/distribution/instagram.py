"""Instagram publishing and insights for professional accounts, with either Instagram Login or a Business system-user token."""
from __future__ import annotations

import re
import time
import urllib.parse as url

from . import core
from .adapters import Adapter, register
from .core import Stop, compact, instant

VERSION = "v26.0"        # the version proven live by the first studios. v27.0 exists since November 2026: test before changing.
IG = f"https://graph.instagram.com/{VERSION}/"
FB = f"https://graph.facebook.com/{VERSION}/"
CORE = "views,reach,likes,comments,shares,saved,total_interactions,ig_reels_avg_watch_time,ig_reels_video_view_total_time"
STILL = "views,reach,likes,comments,shares,saved,total_interactions"
LIFE, RENEW = 60, 40     # days an Instagram Login token lives, and when it is renewed


def base(token):
    return FB if token.startswith("EAA") else IG


@register
class Instagram(Adapter):
    network, code, label = "instagram", "ig", "Instagram"
    formats = ("Reel", "Carousel", "Image", "Story")
    needs_hosting = True
    not_offered = ("completion rate", "replays as a separate figure", "followers gained per Reel", "traffic sources", "retention curve")

    def access(self):
        cfg = self.store.get("instagram")
        if not cfg:
            raise Stop("Account not linked: Instagram")
        if str(cfg.get("id")) != str(self.brand.accounts["instagram"]["id"]):
            raise Stop("The stored Instagram login was made for another account")
        token = cfg["token"]
        if base(token) == IG and time.time() - cfg["saved"] >= RENEW * 86400:
            answer = self.request("https://graph.instagram.com/refresh_access_token?" + url.urlencode(
                {"grant_type": "ig_refresh_token", "access_token": token}), agent=self.brand.agent)
            if not answer.get("access_token"):
                raise Stop("Instagram authorization must be renewed")
            token = answer["access_token"]
            self.store.put("instagram", dict(cfg, token=token, saved=int(time.time())))
        return token

    def ig(self, path, **params):
        return self.call(base(self.token) + path + ("?" + url.urlencode(params) if params else ""))

    def who(self):
        want = self.brand.accounts["instagram"]
        if base(self.token) == FB:
            ident = want["id"]
            if not ident:
                pages = self.ig("me/accounts", fields="instagram_business_account{id,username}")
                found = [p["instagram_business_account"] for p in pages.get("data", [])
                         if p.get("instagram_business_account", {}).get("username", "").casefold() == want["handle"].casefold()]
                if len(found) != 1:
                    raise Stop("This token does not reach the brand's professional Instagram account")
                ident = found[0]["id"]
            me = self.ig(str(ident), fields="id,username,followers_count,media_count")
            me = dict(me, user_id=me.get("id"), account_type="BUSINESS")     # this node exists only for professional accounts
        else:
            me = self.ig("me", fields="user_id,username,account_type,followers_count,media_count")
        if me.get("username", "").casefold() != want["handle"].casefold():
            raise Stop("Instagram: this login belongs to another account")
        if str(me.get("account_type", "")).upper() not in ("BUSINESS", "MEDIA_CREATOR", "CREATOR"):
            raise Stop("Instagram: switch the account to a professional one first")
        facts = {k: int(me[n]) for k, n in (("followers", "followers_count"), ("posts", "media_count")) if me.get(n) is not None}
        return {"id": str(me["user_id"]), "handle": me["username"], "label": "@" + me["username"], "facts": facts}

    @property
    def uid(self):
        return str(self.identity["id"])

    def inventory(self):
        facts, posts, cursor = self.confirm()["facts"], [], ""
        for _ in range(20):
            page = self.ig(self.uid + "/media", fields="id,caption,permalink,media_type,media_product_type,timestamp", limit=50,
                           **({"after": cursor} if cursor else {}))
            for x in page.get("data", []):
                posts.append({"id": x["id"], "title": x.get("caption", ""), "public": True, "published": x["timestamp"],
                              "url": self._link(x["permalink"])})
            paging = page.get("paging", {})
            cursor = paging.get("cursors", {}).get("after") if paging.get("next") else ""
            if not cursor:
                break
        return facts, posts

    @staticmethod
    def _link(permalink):
        if not re.fullmatch(r"https://(?:www\.)?instagram\.com/(?:[\w.]+/)?(?:(?:p|reels?|tv)/[\w-]+|stories/[\w.]+/\d+)/?", permalink or ""):
            raise Stop("Unexpected Instagram link")
        return permalink

    def quota(self, piece):
        rows = self.ig(self.uid + "/content_publishing_limit", fields="quota_usage,config").get("data") or []
        if not rows or int(rows[0]["quota_usage"]) >= int(rows[0].get("config", {}).get("quota_total", 100)):
            raise Stop("Instagram's publishing quota is used up or cannot be read")

    def lint(self, p):
        out, tags = [], re.findall(r"(?<!\w)#\w+", p["text"])
        if len(p["text"]) > 2200:
            out.append("Instagram caption over 2,200 characters")
        if len(tags) > 30:
            out.append("More than 30 hashtags")
        images = p["item"]["media"].get("images", [])
        if p["format"] == "Carousel" and not (2 <= len(images) <= 10 and len(p["alt"]) == len(images)):
            out.append("A carousel needs 2 to 10 images, each with alt text")
        if p["format"] == "Image" and (len(images) != 1 or len(p["alt"]) != 1):
            out.append("An image post needs one image with alt text")
        if p["format"] == "Story" and p["text"].strip():
            out.append("Story text and stickers cannot be sent by the API: put them in the picture or post it in the app")
        return out

    def publish(self, p, media, urls, record, private=False, publish_at=None):
        if private or publish_at:
            raise Stop("Instagram posts are sent at their time, not scheduled ahead")

        def container(form):
            cid = str(self.call(base(self.token) + self.uid + "/media", method="POST", form=form).get("id", ""))
            if not cid.isdigit():
                raise Stop("Instagram did not accept the media")
            record("container", cid)
            for wait in (0, 10, 20, 30, 60, 60, 60, 60):
                if wait:
                    self.pause(wait)
                state = self.ig(cid, fields="status_code").get("status_code")
                if state == "FINISHED":
                    return cid
                if state in ("EXPIRED", "ERROR", "PUBLISHED"):
                    break
            raise Stop("Instagram could not process the media")
        kind = p["format"]
        if kind == "Reel":
            form = {"media_type": "REELS", "video_url": urls["video"], "share_to_feed": "true", "caption": p["text"]}
            if "cover" in urls:
                form["cover_url"] = urls["cover"]
        elif kind == "Carousel":
            names = sorted(k for k in urls if k.startswith("image"))
            children = [container({"image_url": urls[k], "is_carousel_item": "true", "alt_text": a})
                        for k, a in zip(names, p["alt"], strict=True)]
            form = {"media_type": "CAROUSEL", "children": ",".join(children), "caption": p["text"]}
        elif kind == "Image":
            form = {"image_url": urls["image01"], "alt_text": p["alt"][0], "caption": p["text"]}
        elif kind == "Story":
            form = {"media_type": "STORIES", **({"video_url": urls["video"]} if "video" in urls else {"image_url": urls["image01"]})}
        else:
            raise Stop(f"Instagram cannot publish a {kind}")
        cid = container(form)
        self.confirm()
        ident = str(self.call(base(self.token) + self.uid + "/media_publish", method="POST", form={"creation_id": cid}, commit=True).get("id", ""))
        if not ident.isdigit():
            raise Stop("Instagram returned no post id")
        record("remote", ident)
        return ident

    def verify(self, p, ident):
        if not str(ident).isdigit():
            raise Stop("Malformed Instagram post id")
        x = self.ig(ident, fields="id,username,permalink,caption,media_type,media_product_type,timestamp")
        kind = {"Reel": x.get("media_product_type") == "REELS", "Carousel": x.get("media_type") == "CAROUSEL_ALBUM",
                "Image": x.get("media_type") == "IMAGE", "Story": x.get("media_product_type") == "STORY"}[p["format"]]
        if (x.get("id") != ident or x.get("username", "").casefold() != self.brand.accounts["instagram"]["handle"].casefold() or not kind
                or (p["format"] != "Story" and compact(x.get("caption")) != compact(p["text"]))):
            raise Stop("The post on Instagram is not the approved one")
        instant(x["timestamp"])
        return {"id": ident, "url": self._link(x["permalink"]), "published": x["timestamp"]}

    def probe(self):
        out = {"missing": []}
        for what, path, params in (("publishing", "/content_publishing_limit", {"fields": "quota_usage"}),
                                   ("insights", "/insights", {"metric": "reach", "period": "day"})):
            try:
                self.ig(self.uid + path, **params)
            except core.Remote as exc:
                if exc.status not in (400, 403):
                    raise
                out["missing"].append(what)
        cfg = self.store.get("instagram") or {}
        if base(cfg.get("token", "")) == IG and cfg.get("saved"):
            out["days_left"] = max(0, LIFE - int((time.time() - cfg["saved"]) / 86400))
        return out

    def insights(self, post, piece, at):
        def read(metrics):
            rows = self.ig(post["remote"] + "/insights", metric=metrics).get("data", [])
            return {m["name"]: (m.get("values") or [{}])[0].get("value", m.get("total_value", {}).get("value")) for m in rows}
        reel = piece["format"] == "Reel"
        values, gaps = read(CORE if reel else STILL), {}
        if values.get("views") is None:
            raise Stop("Instagram has no data for this post yet")
        if reel:
            try:
                values.update(read("reels_skip_rate"))
            except Stop as exc:
                gaps["reels_skip_rate"] = core.clean(exc)
            if values.get("ig_reels_avg_watch_time") is not None and piece["item"].get("duration"):
                values["watched_pct"] = round(values["ig_reels_avg_watch_time"] / 10 / piece["item"]["duration"], 1)
        return values, gaps
