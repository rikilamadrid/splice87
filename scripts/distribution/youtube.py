"""YouTube Data API v3 and YouTube Analytics API v2."""
from __future__ import annotations

import json
import re
import secrets
import tempfile
import urllib.parse as url
from datetime import timedelta
from pathlib import Path

from . import core
from .adapters import Adapter, register
from .core import UTC, Gone, Remote, Stop, compact, instant

API = "https://www.googleapis.com/youtube/v3/"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/"
REPORTS = "https://youtubeanalytics.googleapis.com/v2/reports?"
TOKEN = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/"
SCOPES = {"read": SCOPE + "youtube.readonly", "analytics": SCOPE + "yt-analytics.readonly", "upload": SCOPE + "youtube.upload",
          "cover, captions, playlist and schedule": SCOPE + "youtube.force-ssl"}
# Quota read from the official table on 2026-12-22: uploads have their own bucket of 100 a day, the rest share 10,000 units.
UNITS = {"thumbnails/set": 50, "playlists": 50, "playlistItems": 50, "videos": 50, "captions": 400}
CORE = ("views,engagedViews,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,"
        "subscribersGained")


def video_url(ident, short=False):
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", ident or ""):
        raise Stop("Malformed YouTube video id")
    return "https://www.youtube.com/" + ("shorts/" if short else "watch?v=") + ident


def rfc3339(at):
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@register
class YouTube(Adapter):
    network, code, label = "youtube", "yt", "YouTube"
    formats = ("Short", "Video")
    not_offered = ("saves", "replays as a separate figure", "viewed versus swiped away", "audience by hour")

    def access(self):
        cfg = self.store.get("youtube")
        if not cfg:
            raise Stop("Account not linked: YouTube")
        if cfg.get("channel") != self.brand.accounts["youtube"]["id"]:
            raise Stop("The stored YouTube login was made for another channel")
        form = {k: cfg[k] for k in ("client_id", "client_secret", "refresh_token") if k in cfg}
        try:
            answer = self.request(TOKEN, method="POST", form=dict(form, grant_type="refresh_token"), agent=self.brand.agent)
        except Remote as exc:
            if exc.status in (400, 401):                 # Google answers 400 when consent was revoked or has expired
                raise Stop("YouTube: authorization must be renewed") from None
            raise
        if not answer.get("access_token"):
            raise Stop("Google gave no access: authorization must be renewed")
        return answer["access_token"]

    def yt(self, path, **params):
        self.count("units", 1)
        return self.call(API + path + "?" + url.urlencode(params))

    def write(self, endpoint, name, **kw):
        self.count("units", UNITS[name])
        return self.call(endpoint, **kw)

    def who(self):
        items = self.yt("channels", part="id,snippet,statistics,contentDetails", mine="true").get("items", [])
        if len(items) != 1:
            raise Stop("The login does not identify exactly one YouTube channel")
        x = items[0]
        facts = {k: int(x["statistics"][n]) for k, n in (("subscribers", "subscriberCount"), ("posts", "videoCount"))
                 if x.get("statistics", {}).get(n) is not None}
        return {"id": x["id"], "handle": x["snippet"].get("customUrl", "").lstrip("@"), "label": x["snippet"].get("title", ""),
                "facts": facts, "uploads": x["contentDetails"]["relatedPlaylists"]["uploads"]}

    def uploads(self, me):
        """Every upload id, private ones included. An answer without a list is an error, never an empty channel."""
        ids, cursor = [], ""
        for _ in range(20):
            page = self.yt("playlistItems", part="contentDetails", playlistId=me["uploads"], maxResults=50,
                           **({"pageToken": cursor} if cursor else {}))
            if "items" not in page:
                raise Stop("YouTube did not return the channel's uploads")
            ids += [x["contentDetails"]["videoId"] for x in page["items"]]
            cursor = page.get("nextPageToken")
            if not cursor:
                break
        return ids, not cursor

    def inventory(self):
        me, posts = self.confirm(), []
        ids, _ = self.uploads(me)
        for n in range(0, len(ids), 50):
            found = self.yt("videos", part="snippet,status,statistics", id=",".join(ids[n:n + 50])).get("items", [])
            if not found:
                raise Stop("YouTube lists uploads but returned none of them: the account cannot be read reliably now")
            for x in found:
                posts.append({"id": x["id"], "title": x["snippet"]["title"], "published": x["snippet"]["publishedAt"],
                              "public": x["status"]["privacyStatus"] == "public", "url": video_url(x["id"]),
                              "views": int(x.get("statistics", {}).get("viewCount", 0))})
        return me["facts"], posts

    def quota(self, piece):
        """YouTube does not report usage; the publisher keeps the day's count and checks it before calling."""

    def lint(self, p):
        out, text = [], p["title"] + "\n" + p["text"]
        if not p["title"].strip() or len(p["title"]) > 100:
            out.append("YouTube title missing or over 100 characters")
        if "<" in text or ">" in text:
            out.append("YouTube refuses angle brackets")
        if len(p["text"].encode()) > 5000:
            out.append("YouTube description over 5,000 bytes")
        if sum(len(t) + 2 for t in p["tags"]) > 500:
            out.append("YouTube tags over 500 characters")
        for flag, what in (("kids", "made for kids"), ("synthetic", "altered or synthetic media")):
            if type(p["flags"].get(flag)) is not bool:
                out.append(f"Declare {what} (yes or no) for YouTube")
        return out

    def publish(self, p, media, urls, record, private=False, publish_at=None):
        """A private upload waits for its copyright checks. With publish_at, YouTube makes it public at that time."""
        video, language = media["video"][0], self.brand.config["language"]
        status = {"privacyStatus": "private" if private or publish_at else "public", "selfDeclaredMadeForKids": p["flags"]["kids"],
                  "containsSyntheticMedia": p["flags"]["synthetic"]}
        if publish_at:
            status["publishAt"] = rfc3339(publish_at)
        body = {"snippet": {"title": p["title"], "description": p["text"], "defaultLanguage": language, "defaultAudioLanguage": language,
                            "categoryId": self.brand.accounts["youtube"]["category"], **({"tags": p["tags"]} if p["tags"] else {})},
                "status": status}
        self.count("uploads", 1)
        _, headers = self.call(UPLOAD + "videos?" + url.urlencode({"uploadType": "resumable", "part": "snippet,status",
                               "notifySubscribers": "true" if p["format"] == "Video" else "false"}), method="POST", data=body,
                               headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(video.stat().st_size)},
                               response_headers=True)
        session = headers.get("Location", "")
        dest = url.urlsplit(session)
        if dest.scheme != "https" or dest.hostname not in ("www.googleapis.com", "youtube.googleapis.com") or \
                not dest.path.startswith("/upload/youtube/"):
            raise Stop("YouTube returned an unexpected upload address")
        ident = self.call(session, method="PUT", file=video, headers={"Content-Type": "video/mp4"}, commit=True).get("id", "")
        video_url(ident)
        record("remote", ident)
        return ident

    def video(self, ident):
        video_url(ident)
        items = self.yt("videos", id=ident, part="snippet,status").get("items", [])
        if not items:
            ids, complete = self.uploads(self.confirm())          # a second source, because one empty answer proves nothing
            if complete and ident not in ids:
                raise Gone("The video is no longer on the channel")
            raise Stop("YouTube lists the video but did not return it: try again")
        if len(items) != 1 or items[0]["id"] != ident or items[0]["snippet"]["channelId"] != self.brand.accounts["youtube"]["id"]:
            raise Stop("The video is not on this channel")
        return items[0]

    def verify(self, p, ident):
        v = self.video(ident)
        s, sn = v["status"], v["snippet"]
        if s["privacyStatus"] != "public" or s.get("uploadStatus") != "processed":
            raise Stop("YouTube is still processing the video or it is not public")
        if s.get("selfDeclaredMadeForKids") is not p["flags"]["kids"] or compact(sn["title"]) != compact(p["title"]) or \
                compact(sn.get("description")) != compact(p["text"]):
            raise Stop("The title, description or audience on YouTube is not the approved one")
        instant(sn["publishedAt"])
        return {"id": ident, "url": video_url(ident, p["format"] == "Short"), "published": sn["publishedAt"]}

    def scheduled(self, ident):
        s = self.video(ident)["status"]
        return {"public": s["privacyStatus"] == "public", "at": s.get("publishAt")}

    def reschedule(self, p, ident, at):
        """at=None makes the video private with no date. That is the emergency hold, so it works even under a stop."""
        # An update deletes whatever it leaves out, so the owner's other settings are sent back as they are.
        kept = {k: v for k, v in self.video(ident)["status"].items() if k in ("embeddable", "license", "publicStatsViewable")}
        status = {**kept, "privacyStatus": "private", "selfDeclaredMadeForKids": p["flags"]["kids"],
                  "containsSyntheticMedia": p["flags"]["synthetic"], **({"publishAt": rfc3339(at)} if at else {})}
        answer = self.write(API + "videos?part=status", "videos", method="PUT", data={"id": ident, "status": status}, hold=at is None)
        if answer.get("id") != ident or answer.get("status", {}).get("privacyStatus") != "private":
            raise Stop("YouTube did not confirm the change")

    # ---- cover, captions, playlist ----
    def extras(self, p, ident, media, done):
        jobs = {"cover": "cover" in media, "captions": "captions" in media, "playlist": bool(p["playlist"])}
        notes = []
        for name, wanted in jobs.items():
            if wanted and not done.get(name):
                try:
                    getattr(self, "_" + name)(p, ident, media)
                    done[name] = core.iso()
                except Stop as exc:
                    notes.append(f"{name}: {core.clean(exc)}")
        return notes

    def _cover(self, p, ident, media):
        path = media["cover"][0]
        answer = self.write(UPLOAD + "thumbnails/set?" + url.urlencode({"videoId": ident, "uploadType": "media"}), "thumbnails/set",
                            method="POST", file=path, headers={"Content-Type": "image/png" if path.suffix.lower() == ".png" else "image/jpeg"})
        if not answer.get("items"):
            raise Stop("YouTube did not confirm the cover")

    def _captions(self, p, ident, media):
        mark, language = "s87" + secrets.token_hex(12), self.brand.config["language"]
        if self.yt("captions", part="id", videoId=ident).get("items"):
            tracks = [x for x in self.yt("captions", part="snippet", videoId=ident)["items"]
                      if x["snippet"].get("trackKind") != "asr" and x["snippet"].get("language") == language]
            if tracks:
                return
        meta = json.dumps({"snippet": {"videoId": ident, "language": language, "name": "", "isDraft": False}})
        with tempfile.NamedTemporaryFile(dir=self.brand.folder) as tmp:
            tmp.write(f"--{mark}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{meta}\r\n--{mark}\r\n"
                      "Content-Type: application/octet-stream\r\n\r\n".encode())
            tmp.write(Path(media["captions"][0]).read_bytes() + f"\r\n--{mark}--\r\n".encode())
            tmp.flush()
            answer = self.write(UPLOAD + "captions?uploadType=multipart&part=snippet", "captions", method="POST", file=tmp.name,
                                headers={"Content-Type": f"multipart/related; boundary={mark}"})
        if not answer.get("id"):
            raise Stop("YouTube did not confirm the captions")

    def _playlist(self, p, ident, media):
        want, found, cursor = p["playlist"], [], ""
        for _ in range(10):
            page = self.yt("playlists", part="snippet", mine="true", maxResults=50, **({"pageToken": cursor} if cursor else {}))
            found += [x["id"] for x in page.get("items", []) if compact(x["snippet"]["title"]) == compact(want["title"])]
            cursor = page.get("nextPageToken")
            if not cursor:
                break
        if len(found) > 1:
            raise Stop("Two playlists share this title: check them in YouTube Studio")
        target = found[0] if found else self.write(API + "playlists?part=snippet,status", "playlists", method="POST", data={
            "snippet": {"title": want["title"], "description": want.get("description", "")}, "status": {"privacyStatus": "public"}})["id"]
        if not self.yt("playlistItems", part="id", playlistId=target, videoId=ident).get("items"):
            self.write(API + "playlistItems?part=snippet", "playlistItems", method="POST", data={
                "snippet": {"playlistId": target, "resourceId": {"kind": "youtube#video", "videoId": ident}}})

    # ---- reading ----
    def report(self, **params):
        data = self.call(REPORTS + url.urlencode(dict(ids="channel==MINE", **params)))
        names = [h["name"] for h in data.get("columnHeaders", [])]
        return [dict(zip(names, row)) for row in data.get("rows", [])]

    def probe(self):
        granted = (self.store.get("youtube") or {}).get("scopes", [])
        missing = [k for k, v in SCOPES.items() if v not in granted]
        if "analytics" not in missing:
            day = (core.now() - timedelta(days=3)).date().isoformat()
            self.report(startDate=day, endDate=day, metrics="views")
        return {"missing": missing}

    def insights(self, post, piece, at):
        span = {"startDate": instant(post["published"]).date().isoformat(), "endDate": at.date().isoformat(),
                "filters": "video==" + post["remote"]}
        rows = self.report(metrics=CORE, **span)
        if not rows:
            raise Stop("YouTube Analytics has no data for this video yet")
        values, gaps = dict(rows[0]), {}
        for name, params, shape in (
                ("traffic_sources", dict(metrics="views", dimensions="insightTrafficSourceType", sort="-views"),
                 lambda r: {x["insightTrafficSourceType"]: x["views"] for x in r}),
                ("countries", dict(metrics="views", dimensions="country", sort="-views", maxResults=10),
                 lambda r: {x["country"]: x["views"] for x in r}),
                ("retention", dict(metrics="audienceWatchRatio", dimensions="elapsedVideoTimeRatio"),
                 lambda r: [[x["elapsedVideoTimeRatio"], x["audienceWatchRatio"]] for x in r])):
            try:
                values[name] = shape(self.report(**params, **span))
            except Stop as exc:
                gaps[name] = core.clean(exc)
        return values, gaps
