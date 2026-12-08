#!/usr/bin/env python3
"""YouTube archive intelligence (SPLICE87 skill): discover, catalogue, search and rank published videos.

Standard library only. Metadata comes from one of three backends, detected in this order:
  ytdlp   yt-dlp (optional, user-installed; run with --ignore-config and without browser cookies)
  api     YouTube Data API v3 with your own key (FILM_EDITOR_YOUTUBE_API_KEY or YOUTUBE_API_KEY, or
          {"api_key": "..."} in FILM_EDITOR_HOME/youtube.json). Gives dates, durations, captions flag,
          licence and definition, but no stream formats.
  json    --from-json FILE: saved `yt-dlp -J` output (a video, a playlist or a list). Works offline.
Discovery is metadata only: nothing is downloaded (thumbnails only with --thumbnails).

Commands:
  discover INPUT... [--from-file F] [--archive DIR | --name NAME] [--backend auto|ytdlp|api|json]
           [--from-json F] [--tabs videos,shorts] [--page-size 50] [--limit N] [--incremental]
           [--details N] [--refresh] [--thumbnails]
      INPUT: a channel URL, @handle, playlist URL, video URL or ID; several may be given (a collection).
      Pages through channels and playlists, merges into the archive manifest (deduplicated by video ID),
      fetches per-video details for up to N videos (default 50, cached; --refresh re-fetches), and flags
      possible re-uploads. --incremental stops paging at the first page whose videos are all known.
  list     [--archive DIR] [--query WORDS] [--any WORDS] [--year Y] [--after DATE] [--before DATE]
           [--min-duration T] [--max-duration T] [--max-height H] [--kind video|short|live]
           [--sort oldest|newest|longest|shortest|views|title] [--limit N] [--json] [--show-description]
  show     VIDEO_ID [--archive DIR]           full normalised record (formats summary, chapters, captions)
  recommend [--archive DIR] [--for remaster|restoration|reels|directors-cut] [--theme WORDS] [--top 10] [--json]
      Ranks candidates with reasons. Evidence level per video: metadata, preview or deep (from remaster.py assess).
  select   VIDEO_ID... --project ROOT [--archive DIR]   record the selection in ROOT/.film-editor/remaster/
  rights   --basis owner|licence|permission --note TEXT [--channel UC…] [--archive DIR]
      Records why acquisition is authorised, scoped to the archive's channel (or the --channel IDs given);
      yt_acquire.py requires it and refuses videos from other channels.
  status   [--archive DIR]                     counts, sources, last scans, dependency versions

Archive location: FILM_EDITOR_HOME/archives/youtube/<name>/ (default ~/.splice87/...), or --archive DIR.
It holds archive.json (the manifest), details/<id>.json, log.jsonl and, if asked, thumbs/. It never goes in
the skill's repository. Exit codes: 0 ok, 1 nothing succeeded or bad input, 2 partial (some inputs failed).
"""
import argparse
import datetime as dt
import difflib
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yt_common as C  # noqa: E402

API_BASE = "https://www.googleapis.com/youtube/v3"
THUMB_HOSTS = {"i.ytimg.com", "i9.ytimg.com", "img.youtube.com", "yt3.ggpht.com"}


# ---------------------------------------------------------------- normalisation

def ymd(s):
    if not s:
        return None
    s = str(s)
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else None


def iso_duration(s):
    """ISO 8601 duration (PT1H2M3S) -> seconds."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", s or "")
    if not m:
        return None
    d, h, mi, se = (float(x) if x else 0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def parse_time(s):
    """'90', '1:30', '1:02:03' -> seconds."""
    if s is None:
        return None
    parts = str(s).split(":")
    try:
        v = 0.0
        for p in parts:
            v = v * 60 + float(p)
        return v
    except ValueError:
        raise SystemExit(f"not a duration: {s!r} (use seconds or m:ss)")


def formats_summary(formats):
    vids = [f for f in formats or [] if f.get("vcodec") not in (None, "none") and f.get("height")]
    auds = [f for f in formats or [] if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")]
    if not vids and not auds:
        return None
    top = max(vids, key=lambda f: (f.get("height") or 0, f.get("fps") or 0, f.get("tbr") or 0), default=None)
    return {
        "count": len(formats or []),
        "max_height": max((f["height"] for f in vids), default=None),
        "max_width": max((f.get("width") or 0 for f in vids), default=None) or None,
        "max_fps": max((f.get("fps") or 0 for f in vids), default=None) or None,
        "heights": sorted({f["height"] for f in vids}),
        "video_codecs": sorted({str(f.get("vcodec")).split(".")[0] for f in vids}),
        "audio_codecs": sorted({str(f.get("acodec")).split(".")[0] for f in auds}),
        "max_abr": max((f.get("abr") or 0 for f in auds), default=None) or None,
        "hdr": any(str(f.get("dynamic_range") or "SDR").upper() not in ("SDR", "NONE") for f in vids),
        "top": {k: top.get(k) for k in ("format_id", "vcodec", "width", "height", "fps", "dynamic_range")} if top else None,
    }


def slim_formats(formats):
    keep = ("format_id", "ext", "vcodec", "acodec", "width", "height", "fps", "tbr", "vbr", "abr", "asr",
            "audio_channels", "dynamic_range", "filesize", "filesize_approx", "protocol", "language",
            "format_note", "has_drm", "container")
    return [{k: f.get(k) for k in keep if f.get(k) is not None} for f in formats or []]


def heatmap_peaks(heatmap, n=5):
    """The most-replayed moments as [{start, end, value}], strongest first (YouTube's public heatmap)."""
    if not heatmap:
        return []
    pts = sorted(heatmap, key=lambda h: -(h.get("value") or 0))
    out = []
    for h in pts:
        s, e = h.get("start_time"), h.get("end_time")
        if s is None or any(abs(s - o["start"]) < 15 for o in out):
            continue
        out.append({"start": round(s, 2), "end": round(e, 2), "value": round(h.get("value") or 0, 3)})
        if len(out) == n:
            break
    return out


def kind_of(rec):
    if rec.get("live_status") in ("was_live", "is_live", "post_live"):
        return "live"
    url = rec.get("source_url") or ""
    if "/shorts/" in url or (rec.get("duration") and rec["duration"] <= 60 and rec.get("vertical")):
        return "short"
    return "video"


def normalize_flat(e):
    vid = e.get("id")
    if not vid or not C.VIDEO_ID_RE.match(str(vid)):
        return None
    thumbs = e.get("thumbnails") or []
    rec = {"id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": e.get("title"),
           "duration": e.get("duration"), "view_count": e.get("view_count"),
           "published": ymd(e.get("upload_date")) or (dt.datetime.fromtimestamp(e["timestamp"], dt.timezone.utc).date().isoformat()
                                                      if e.get("timestamp") else None),
           "thumbnail": (thumbs[-1].get("url") if thumbs else e.get("thumbnail")),
           "live_status": e.get("live_status"), "availability": e.get("availability"),
           "source_url": e.get("url") if isinstance(e.get("url"), str) else None}
    return {k: v for k, v in rec.items() if v is not None}


def normalize_details(info):
    """A yt-dlp -J video document -> (record fields, details document)."""
    vid = info.get("id")
    C.valid_video_id(vid)
    fs = info.get("formats") or []
    w, h = info.get("width"), info.get("height")
    subs = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    rec = {
        "id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": info.get("title"),
        "description": info.get("description"), "published": ymd(info.get("upload_date")),
        "timestamp": info.get("timestamp"), "duration": info.get("duration"),
        "channel": info.get("channel"), "channel_id": info.get("channel_id"),
        "thumbnail": info.get("thumbnail"), "tags": info.get("tags") or [], "categories": info.get("categories") or [],
        "license": info.get("license"), "availability": info.get("availability"),
        "live_status": info.get("live_status"), "view_count": info.get("view_count"),
        "like_count": info.get("like_count"), "comment_count": info.get("comment_count"),
        "chapters": [{"start": c.get("start_time"), "end": c.get("end_time"), "title": c.get("title")}
                     for c in info.get("chapters") or []],
        "captions": {"manual": sorted(subs), "auto_languages": len(auto)},
        "formats_summary": formats_summary(fs), "drm": bool(info.get("_has_drm")) or any(f.get("has_drm") for f in fs),
        "vertical": bool(w and h and h > w), "heatmap_peaks": heatmap_peaks(info.get("heatmap")),
        "language": info.get("language"), "age_limit": info.get("age_limit"),
    }
    details = {"id": vid, "fetched": C.now(), "backend": "ytdlp", "extractor_version": (info.get("_version") or {}).get("version"),
               "formats": slim_formats(fs), "chapters": rec["chapters"], "captions": {"manual": {k: [x.get("ext") for x in v] for k, v in subs.items()},
                                                                                    "auto": sorted(auto)[:200]},
               "heatmap": [{"start": x.get("start_time"), "end": x.get("end_time"), "value": x.get("value")}
                           for x in info.get("heatmap") or []],
               "thumbnails": [{"url": t.get("url"), "width": t.get("width"), "height": t.get("height")}
                              for t in info.get("thumbnails") or [] if t.get("width")][-6:],
               "width": w, "height": h, "fps": info.get("fps"), "dynamic_range": info.get("dynamic_range")}
    return {k: v for k, v in rec.items() if v is not None}, C.clean(details)


def normalize_api(item):
    """A YouTube Data API v3 `videos` resource -> (record fields, details document)."""
    vid = item["id"]
    C.valid_video_id(vid)
    sn, cd, st, stats = (item.get(k, {}) for k in ("snippet", "contentDetails", "status", "statistics"))
    thumbs = sn.get("thumbnails") or {}
    best = max(thumbs.values(), key=lambda t: t.get("width") or 0, default={})
    rec = {"id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "title": sn.get("title"),
           "description": sn.get("description"), "published": ymd(sn.get("publishedAt")),
           "duration": iso_duration(cd.get("duration")), "channel": sn.get("channelTitle"),
           "channel_id": sn.get("channelId"), "thumbnail": best.get("url"), "tags": sn.get("tags") or [],
           "license": {"creativeCommon": "Creative Commons Attribution license (reuse allowed)",
                       "youtube": "Standard YouTube License"}.get(st.get("license"), st.get("license")),
           "availability": st.get("privacyStatus"),
           "live_status": {"none": "not_live", "live": "is_live", "upcoming": "is_upcoming"}.get(sn.get("liveBroadcastContent")),
           "view_count": int(stats["viewCount"]) if stats.get("viewCount") else None,
           "like_count": int(stats["likeCount"]) if stats.get("likeCount") else None,
           "captions": {"manual": ["(available)"] if cd.get("caption") == "true" else [], "auto_languages": None},
           "formats_summary": {"definition": cd.get("definition"), "max_height": 720 if cd.get("definition") == "hd" else 480,
                               "estimated": True}}
    details = {"id": vid, "fetched": C.now(), "backend": "api", "formats": [], "chapters": [],
               "captions": {"api_caption_flag": cd.get("caption")}, "definition": cd.get("definition"),
               "dimension": cd.get("dimension"), "projection": cd.get("projection")}
    return {k: v for k, v in rec.items() if v is not None}, details


# ---------------------------------------------------------------- backends

class Backend:
    name = "?"
    signals_end = False                                   # True: a None sentinel marks the last page

    def page(self, parsed, tab, start, size):
        """-> (list of flat entries, title) for entries start..start+size-1 (1-based)."""
        raise NotImplementedError

    def details(self, ids):
        """-> {id: (record, details) or Exception}"""
        raise NotImplementedError


class YtdlpBackend(Backend):
    name = "ytdlp"

    def page(self, parsed, tab, start, size):
        url = C.channel_tab_url(parsed, tab) if parsed["kind"] == "channel" else parsed["url"]
        cmd = C.ytdlp_cmd("-J", "--flat-playlist", "--playlist-start", start, "--playlist-end", start + size - 1, url=url)
        data, err = C.run_json(cmd)
        if err:
            raise RuntimeError(err)
        return [e for e in data.get("entries") or [] if isinstance(e, dict)], data.get("title")

    def details(self, ids):
        out = {}
        for vid in ids:
            data, err = C.run_json(C.ytdlp_cmd("-J", "--skip-download", "--no-playlist",
                                               url=f"https://www.youtube.com/watch?v={vid}"), timeout=180)
            out[vid] = RuntimeError(err) if err else normalize_details(data)
        return out


class ApiBackend(Backend):
    name = "api"
    signals_end = True

    def __init__(self, key, base=None):
        self.key = key
        self.base = base or os.environ.get("FILM_EDITOR_YOUTUBE_API_BASE") or API_BASE
        u = urllib.parse.urlsplit(self.base)
        if not (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost"))):
            raise SystemExit("FILM_EDITOR_YOUTUBE_API_BASE must be https (or http on loopback for tests)")
        self._uploads = {}
        self._tokens = {}

    def get(self, resource, **params):
        params["key"] = self.key
        url = f"{self.base}/{resource}?{urllib.parse.urlencode(params)}"
        for attempt in range(4):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "film-editor"}),
                                            timeout=30) as r:
                    return json.loads(r.read().decode())
            except urllib.error.HTTPError as e:
                body = e.read().decode(errors="replace")[:400]
                if e.code in (429, 500, 503) and attempt < 3:
                    time.sleep(min(8, 2 ** attempt) * float(os.environ.get("FILM_EDITOR_BACKOFF", "1")))
                    continue
                raise RuntimeError(C.redact(f"YouTube Data API HTTP {e.code}: {body}"))
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < 3:
                    time.sleep(min(8, 2 ** attempt) * float(os.environ.get("FILM_EDITOR_BACKOFF", "1")))
                    continue
                raise RuntimeError(C.redact(f"YouTube Data API unreachable: {e}"))

    def uploads_playlist(self, parsed):
        if parsed["id"] in self._uploads:
            return self._uploads[parsed["id"]]
        style, ident = parsed.get("style"), parsed["id"]
        q = {"handle": {"forHandle": ident}, "channel": {"id": ident}, "user": {"forUsername": ident.split("/", 1)[-1]}}.get(style)
        if not q:
            raise RuntimeError("the Data API cannot resolve /c/ custom URLs; use the @handle or /channel/UC… URL")
        j = self.get("channels", part="contentDetails,snippet", **q)
        items = j.get("items") or []
        if not items:
            raise RuntimeError("channel not found")
        pl = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        self._uploads[parsed["id"]] = (pl, items[0]["snippet"].get("title"))
        return self._uploads[parsed["id"]]

    def page(self, parsed, tab, start, size):
        if parsed["kind"] == "channel":
            if tab != "videos":
                return [], None                          # the uploads playlist already holds every tab
            pl, title = self.uploads_playlist(parsed)
        else:
            pl, title = parsed["id"], None
        key = (pl, start)
        params = {"part": "contentDetails,snippet", "playlistId": pl, "maxResults": min(50, size)}
        if start > 1:
            tok = self._tokens.get(key)
            if not tok:
                return [], title
            params["pageToken"] = tok
        j = self.get("playlistItems", **params)
        if j.get("nextPageToken"):
            self._tokens[(pl, start + len(j.get("items") or []))] = j["nextPageToken"]
        entries = []
        for it in j.get("items") or []:
            vid = (it.get("contentDetails") or {}).get("videoId")
            sn = it.get("snippet") or {}
            entries.append({"id": vid, "title": sn.get("title"),
                            "upload_date": (it.get("contentDetails") or {}).get("videoPublishedAt", "")[:10].replace("-", "")})
        if not j.get("nextPageToken"):
            entries.append(None)                         # sentinel: last page
        return entries, title

    def details(self, ids):
        out = {}
        ids = list(ids)
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            try:
                j = self.get("videos", part="snippet,contentDetails,status,statistics", id=",".join(chunk))
            except RuntimeError as e:
                out.update({v: e for v in chunk})
                continue
            got = {it["id"]: normalize_api(it) for it in j.get("items") or []}
            for v in chunk:
                out[v] = got.get(v, RuntimeError("not returned by the API (private, deleted or not public)"))
        return out


class JsonBackend(Backend):
    name = "json"

    def __init__(self, path):
        data = json.loads(Path(path).read_text())
        docs = data if isinstance(data, list) else [data]
        self.entries, self.full = [], {}
        for d in docs:
            for e in (d.get("entries") or []) if d.get("_type") == "playlist" else [d]:
                if isinstance(e, dict) and e.get("id"):
                    self.entries.append(e)
                    if e.get("formats") is not None or e.get("upload_date"):
                        self.full[e["id"]] = e

    def page(self, parsed, tab, start, size):
        if tab not in (None, "videos"):
            return [], None
        return self.entries[start - 1:start - 1 + size], None

    def details(self, ids):
        out = {}
        for v in ids:
            out[v] = normalize_details(self.full[v]) if v in self.full else RuntimeError("no details in the JSON file")
        return out


def api_key():
    for name in C.SECRET_ENV:
        if os.environ.get(name):
            return os.environ[name]
    cfg = C.home() / "youtube.json"
    if cfg.exists():
        if cfg.stat().st_mode & 0o077:
            print(f"WARN  {cfg} is readable by other users; `chmod 600` it (it holds an API key)", file=sys.stderr)
        return (C.read_json(cfg, {}) or {}).get("api_key")
    return None


def pick_backend(name, from_json=None):
    if from_json or name == "json":
        if not from_json:
            raise SystemExit("--backend json needs --from-json FILE")
        return JsonBackend(from_json)
    if name in ("auto", "ytdlp") and C.which("yt-dlp"):
        return YtdlpBackend()
    if name in ("auto", "api"):
        key = api_key()
        if key:
            return ApiBackend(key)
    if name == "api":
        raise SystemExit("no YouTube Data API key: set FILM_EDITOR_YOUTUBE_API_KEY (or YOUTUBE_API_KEY), or put "
                         '{"api_key": "..."} in FILM_EDITOR_HOME/youtube.json with mode 600')
    sys.exit(C.INSTALL["yt-dlp"])


# ---------------------------------------------------------------- manifest operations

def merge(rec_old, new, source_key=None, position=None):
    r = dict(rec_old or {})
    for k, v in new.items():
        if v not in (None, "", [], {}):
            r[k] = v
    disc = r.setdefault("discovery", {"first_seen": C.now(), "sources": []})
    disc["last_seen"] = C.now()
    if source_key and source_key not in disc["sources"]:
        disc["sources"].append(source_key)
    if position is not None:
        disc.setdefault("positions", {})[source_key] = position
    return r


def norm_title(t):
    t = C.slug(t or "", 200).replace("-", " ")
    t = re.sub(r"\b(remaster(ed)?|hd|4k|1080p|720p|official|video|re ?upload|v\d+|final)\b", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def find_duplicates(videos):
    """Possible re-uploads: very similar titles and durations within 2 s. Exact duplicates (same ID) are
    already merged. Returns {id: [other ids]}."""
    timed = sorted(((v["id"], norm_title(v.get("title")), v["duration"]) for v in videos.values()
                    if v.get("title") and v.get("duration")), key=lambda x: x[2])
    untimed = [(v["id"], norm_title(v.get("title"))) for v in videos.values() if v.get("title") and not v.get("duration")]
    dup = {}
    def similar(ta, tb, need):
        if not ta or not tb:
            return False
        sm = difflib.SequenceMatcher(None, ta, tb)
        return sm.real_quick_ratio() >= need and sm.quick_ratio() >= need and sm.ratio() >= need
    def mark(a, b):
        dup.setdefault(a, []).append(b)
        dup.setdefault(b, []).append(a)
    for i, (a, ta, da) in enumerate(timed):               # only neighbours within 2 s are compared
        for b, tb, db in timed[i + 1:]:
            if db - da > 2.0:
                break
            if similar(ta, tb, 0.6 if da > 20 else 0.9):
                mark(a, b)
    by_title = {}
    for a, ta in untimed:                                 # no duration: near-identical titles only
        by_title.setdefault(ta[:12], []).append((a, ta))
    for group in by_title.values():
        for i, (a, ta) in enumerate(group):
            for b, tb in group[i + 1:]:
                if similar(ta, tb, 0.9):
                    mark(a, b)
    return dup


class _SameHosts(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.hostname not in THUMB_HOSTS:
            raise urllib.error.URLError(f"thumbnail redirect to another host refused: {u.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_thumbnail(url, dest):
    u = urllib.parse.urlsplit(url or "")
    if u.scheme != "https" or u.hostname not in THUMB_HOSTS:
        return False
    if dest.exists():
        return True
    opener = urllib.request.build_opener(_SameHosts)
    with opener.open(urllib.request.Request(url, headers={"User-Agent": "film-editor"}), timeout=30) as r:
        data = r.read(5 * 1024 * 1024)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, dest)
    return True


def cmd_discover(a):
    inputs, errors = C.parse_inputs(a.inputs, a.from_file)
    for e in errors:
        print("SKIP ", e, file=sys.stderr)
    if not inputs and not a.from_json:
        print("no valid YouTube input. Accepted: channel URL, @handle, playlist URL, video URL or 11-character ID.",
              file=sys.stderr)
        return 1
    if not inputs and a.from_json:
        inputs = [{"kind": "playlist", "id": "from-json", "url": "", "tab": None, "input": str(a.from_json)}]
    backend = pick_backend(a.backend, a.from_json)
    if backend.name == "api" and a.page_size > 50:
        a.page_size = 50                                  # the Data API returns at most 50 items per page
    name = a.name or next((p["id"].lstrip("@") for p in inputs if p["kind"] == "channel"), None) or inputs[0]["id"]
    folder = C.archive_dir(a.archive, name)
    tabs = [t.strip() for t in a.tabs.split(",") if t.strip()]
    failed = detail_failed = 0
    with C.locked(folder):
        man = C.load_archive(folder)
        before = set(man["videos"])
        for p in inputs:
            skey = f"{p['kind']}:{p['id']}"
            src = next((s for s in man["sources"] if s["key"] == skey), None)
            if not src:
                src = {"key": skey, "kind": p["kind"], "url": p["url"], "added": C.now()}
                man["sources"].append(src)
            src.update({"last_scan": C.now(), "backend": backend.name, "errors": []})
            if p["kind"] == "video":
                man["videos"][p["id"]] = merge(man["videos"].get(p["id"]), {"id": p["id"], "url": p["url"]}, skey)
                src.update({"complete": True, "entries_seen": 1})
                continue
            seen = 0
            for tab in (tabs if p["kind"] == "channel" else [None]):
                start = 1
                while True:
                    if a.limit and seen >= a.limit:
                        src["stopped"] = f"limit {a.limit}"
                        break
                    size = min(a.page_size, a.limit - seen) if a.limit else a.page_size
                    try:
                        entries, title = backend.page(p, tab, start, size)
                    except (RuntimeError, C.InputError) as e:
                        src["errors"].append(f"{tab or 'list'} page from {start}: {C.redact(e)}")
                        C.log_event(folder, "page-error", source=skey, start=start, error=str(e))
                        failed += 1
                        break
                    last = bool(entries) and entries[-1] is None
                    entries = [e for e in entries if e]
                    if title:
                        src["title"] = title
                    new_here = 0
                    for i, e in enumerate(entries):
                        rec = normalize_flat(e)
                        if not rec:
                            continue
                        if tab == "shorts":
                            rec["source_url"] = f"https://www.youtube.com/shorts/{rec['id']}"
                        if rec["id"] not in man["videos"]:
                            new_here += 1
                        man["videos"][rec["id"]] = merge(man["videos"].get(rec["id"]), rec, skey, start + i)
                    seen += len(entries)
                    C.log_event(folder, "page", source=skey, tab=tab, start=start, entries=len(entries), new=new_here)
                    if a.incremental and entries and new_here == 0:
                        src["stopped"] = "incremental: a whole page was already known"
                        break
                    if last or not entries or (not backend.signals_end and len(entries) < size):
                        src["complete"] = not (a.limit and seen >= a.limit)
                        break
                    start += len(entries)
            src["entries_seen"] = seen
        # details (cached per video)
        want = [v for v in man["videos"] if a.refresh or not C.details_path(folder, v).exists()]
        want = want[:a.details] if a.details >= 0 else want
        got = backend.details(want) if want else {}
        for vid, res in got.items():
            if isinstance(res, Exception):
                man["videos"][vid]["errors"] = [C.redact(res)]
                C.log_event(folder, "details-error", id=vid, error=str(res))
                failed += 1
                detail_failed += 1
                continue
            rec, det = res
            C.write_json(C.details_path(folder, vid), det)
            man["videos"][vid] = merge(man["videos"][vid], rec)
            man["videos"][vid]["details_fetched"] = det["fetched"]
            man["videos"][vid].pop("errors", None)
            man["videos"][vid]["kind"] = kind_of(man["videos"][vid])
        for v in man["videos"].values():
            v.setdefault("kind", kind_of(v))
        dups = find_duplicates(man["videos"])
        for vid, rec in man["videos"].items():
            if dups.get(vid):
                rec["possible_duplicates"] = sorted(dups[vid])
            else:
                rec.pop("possible_duplicates", None)
        if a.thumbnails:
            for vid, rec in man["videos"].items():
                try:
                    if fetch_thumbnail(rec.get("thumbnail"), folder / "thumbs" / f"{vid}.jpg"):
                        rec["thumbnail_local"] = f"thumbs/{vid}.jpg"
                except (OSError, urllib.error.URLError) as e:
                    C.log_event(folder, "thumb-error", id=vid, error=str(e))
        C.save_archive(folder, man)
    new = len(set(man["videos"]) - before)
    C.log_event(folder, "discover", inputs=len(inputs), videos=len(man["videos"]), new=new, details=len(got), failed=failed)
    pending = sum(1 for v in man["videos"] if not C.details_path(folder, v).exists())
    print(f"archive {folder}: {len(man['videos'])} videos ({new} new), details fetched for {len(got) - detail_failed}, "
          f"{pending} still without details{', ' + str(failed) + ' failure(s)' if failed else ''}")
    for s in man["sources"]:
        for e in s.get("errors") or []:
            print(f"WARN  {s['key']}: {e}")
    if dups:
        print(f"possible re-uploads: {len(dups)} videos flagged (see `list --json` possible_duplicates)")
    if pending and a.details >= 0:
        print("  dates, chapters and formats need details: re-run with a larger --details (cached; only missing ones are fetched)")
    return 1 if failed and not man["videos"] else (2 if failed else 0)


# ---------------------------------------------------------------- browsing

def matches(rec, words, any_words):
    hay = " ".join([rec.get("title") or "", rec.get("description") or "", " ".join(rec.get("tags") or []),
                    " ".join(c.get("title") or "" for c in rec.get("chapters") or [])])
    hay = C.slug(hay, 100000).replace("-", " ")
    def has(w):
        return re.search(rf"\b{re.escape(C.slug(w, 200).replace('-', ' '))}", hay) is not None
    if words and not all(has(w) for w in words):
        return False
    if any_words and not any(has(w) for w in any_words):
        return False
    return True


def filtered(man, a):
    out = []
    after, before = ymd(a.after) if a.after else None, ymd(a.before) if a.before else None
    lo, hi = parse_time(a.min_duration), parse_time(a.max_duration)
    for rec in man["videos"].values():
        pub = rec.get("published")
        if a.year and not (pub and pub.startswith(str(a.year))):
            continue
        if after and not (pub and pub >= after):
            continue
        if before and not (pub and pub <= before):
            continue
        d = rec.get("duration")
        if lo is not None and not (d and d >= lo):
            continue
        if hi is not None and not (d and d <= hi):
            continue
        mh = (rec.get("formats_summary") or {}).get("max_height")
        if a.max_height and not (mh and mh <= a.max_height):
            continue
        if a.kind and rec.get("kind", "video") != a.kind:
            continue
        if not matches(rec, (a.query or "").split(), (a.any or "").split()):
            continue
        out.append(rec)
    keys = {"oldest": lambda r: r.get("published") or "9999", "newest": lambda r: r.get("published") or "",
            "longest": lambda r: r.get("duration") or 0, "shortest": lambda r: r.get("duration") or 1e9,
            "views": lambda r: r.get("view_count") or 0, "title": lambda r: (r.get("title") or "").lower()}
    out.sort(key=keys[a.sort], reverse=a.sort in ("newest", "longest", "views"))
    return out[:a.limit] if a.limit else out


def mmss(s):
    if s is None:
        return "?"
    s = int(round(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def cmd_list(a):
    folder = C.find_archive(a.archive)
    man = C.load_archive(folder)
    rows = filtered(man, a)
    if a.json:
        keep = ("id", "url", "title", "published", "duration", "kind", "view_count", "license", "possible_duplicates")
        print(json.dumps([{k: r.get(k) for k in keep if r.get(k) is not None} | {"max_height": (r.get("formats_summary") or {}).get("max_height")}
                          for r in rows], indent=1, ensure_ascii=False))
        return 0
    print(f"{len(rows)} of {len(man['videos'])} videos in {folder.name}")
    for r in rows:
        mh = (r.get("formats_summary") or {}).get("max_height")
        flag = " [dup?]" if r.get("possible_duplicates") else ""
        print(f"{r['id']}  {r.get('published') or '????-??-??'}  {mmss(r.get('duration')):>8}  "
              f"{(str(mh) + 'p') if mh else '   ?':>6}  {r.get('kind', 'video'):5}  {(r.get('title') or '(no title yet)')[:70]}{flag}")
        if a.show_description and r.get("description"):
            print("      " + r["description"][:300].replace("\n", " "))
    return 0


def cmd_show(a):
    folder = C.find_archive(a.archive)
    man = C.load_archive(folder)
    vid = C.valid_video_id(a.video_id)
    if vid not in man["videos"]:
        print(f"{vid} is not in this archive (run discover with its URL)", file=sys.stderr)
        return 1
    out = dict(man["videos"][vid])
    det = C.read_json(C.details_path(folder, vid))
    if det:
        out["details_file"] = str(C.details_path(folder, vid))
        out["format_count"] = len(det.get("formats") or [])
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- recommendations

WEIGHTS = {  # technical, story, short_form, source, theme
    "remaster": (0.30, 0.30, 0.10, 0.20, 0.10),
    "restoration": (0.50, 0.15, 0.00, 0.25, 0.10),
    "reels": (0.10, 0.25, 0.45, 0.10, 0.10),
    "directors-cut": (0.15, 0.45, 0.10, 0.20, 0.10),
}


def score_video(rec, ctx, theme_words):
    reasons, risks = [], []
    fs = rec.get("formats_summary") or {}
    mh = fs.get("max_height")
    pub = rec.get("published")
    years = (dt.date.today() - dt.date.fromisoformat(pub)).days / 365.25 if pub else None
    # technical improvement opportunity
    if mh is None:
        res_gain = 0.4
    else:
        res_gain = 1.0 if mh <= 360 else 0.8 if mh <= 480 else 0.55 if mh <= 720 else 0.3 if mh <= 1080 else 0.1
    age_gain = min(1.0, years / 10) if years is not None else 0.3
    tech = 0.6 * res_gain + 0.4 * age_gain
    if mh:
        reasons.append(f"published at up to {mh}p" + (" (low resolution: visible gain from careful restoration)" if mh <= 480 else ""))
    if years is not None and years >= 5:
        reasons.append(f"{years:.0f} years old: grading, sound and pacing conventions have moved on")
    if (fs.get("max_fps") or 30) < 24:
        risks.append(f"low frame rate ({fs.get('max_fps')} fps)")
    level = "metadata"
    assess = rec.get("analysis") or {}
    if assess.get("issues") is not None:
        level = assess.get("level", "deep")
        sev = sum({"high": 1.0, "medium": 0.6, "low": 0.25}.get(i.get("severity"), 0.3) for i in assess["issues"])
        tech = 0.4 * tech + 0.6 * min(1.0, sev / 3)
        if assess["issues"]:
            reasons.append("measured problems: " + ", ".join(i["kind"] for i in assess["issues"][:4]))
    # storytelling potential (proxies; a person must judge the film itself)
    d = rec.get("duration") or 0
    dur_fit = 1.0 if 120 <= d <= 1800 else 0.6 if 45 <= d < 120 or 1800 < d <= 3600 else 0.25
    chapters = len(rec.get("chapters") or [])
    peaks = rec.get("heatmap_peaks") or []
    views = rec.get("view_count")
    resonance = ctx["views_rank"].get(rec["id"], 0.5) if views is not None else 0.5
    story = 0.45 * dur_fit + 0.2 * min(1, chapters / 4) + 0.15 * min(1, len(peaks) / 3) + 0.2 * resonance
    if chapters:
        reasons.append(f"{chapters} chapters: an existing structure to refine")
    if views is not None and resonance >= 0.75:
        reasons.append("among the most watched in this archive (audience resonance; not a quality judgement)")
    if assess.get("shots"):
        story = 0.7 * story + 0.3 * min(1, assess["shots"] / 40)
    # short-form potential
    vertical_src = rec.get("vertical")
    short = 0.0 if rec.get("kind") == "short" else (0.4 * min(1, d / 180) + 0.4 * min(1, len(peaks) / 3) + 0.2 * (1 if d >= 60 else 0))
    if peaks:
        reasons.append(f"{len(peaks)} most-replayed moments (YouTube heatmap): ready-made candidates for reels")
    if assess.get("vertical_ready") is not None:
        short = 0.6 * short + 0.4 * assess["vertical_ready"]
    if rec.get("kind") == "short":
        risks.append("already a Short")
    # source availability and feasibility
    local = rec.get("local") or {}
    best = min((C.SOURCE_PRIORITY.get(k, 9) for k in local.get("kinds", [])), default=4)
    source = {1: 1.0, 2: 0.9, 3: 0.75, 4: 0.45}.get(best, 0.45)
    reasons.append({1: "original footage located", 2: "an original master or project located",
                    3: "a creator archive download (Studio/Takeout) is available"}.get(best,
                   "only the YouTube copy is known so far (search for originals before committing)"))
    if rec.get("drm") or rec.get("availability") in ("needs_auth", "subscriber_only", "premium_only", "private"):
        source = min(source, 0.1)
        risks.append("not acquirable from YouTube without authentication: use Studio/Takeout")
    theme = 0.5
    if theme_words:
        theme = 1.0 if matches(rec, [], theme_words) else 0.0
        if theme:
            reasons.append("matches the theme: " + " ".join(theme_words))
    complexity_min = d / 60 * (1.5 if mh and mh <= 480 else 1.0) * (1.3 if best == 4 else 1.0)
    complexity = "low" if complexity_min < 4 else "medium" if complexity_min < 15 else "high"
    return {"technical": round(tech, 3), "story": round(story, 3), "short_form": round(short, 3),
            "source": round(source, 3), "theme": theme, "complexity": complexity, "evidence": level,
            "reasons": reasons, "risks": risks}


def cmd_recommend(a):
    folder = C.find_archive(a.archive)
    man = C.load_archive(folder)
    vids = [v for v in man["videos"].values() if v.get("live_status") not in ("is_live", "is_upcoming")]
    by_views = sorted((v for v in vids if v.get("view_count") is not None), key=lambda v: v["view_count"])
    ctx = {"views_rank": {v["id"]: (i + 1) / len(by_views) for i, v in enumerate(by_views)}}
    theme = (a.theme or "").split()
    w = WEIGHTS[a.for_]
    ranked = []
    for v in vids:
        s = score_video(v, ctx, theme)
        if theme and not s["theme"]:
            continue
        total = sum(x * y for x, y in zip(w, (s["technical"], s["story"], s["short_form"], s["source"], s["theme"])))
        expected = "large" if s["technical"] > 0.65 or (a.for_ != "restoration" and s["story"] > 0.7) else \
            "moderate" if total > 0.45 else "modest"
        ranked.append({"id": v["id"], "title": v.get("title"), "published": v.get("published"),
                       "duration": v.get("duration"), "score": round(total, 3), "expected_improvement": expected, **s})
    ranked.sort(key=lambda r: -r["score"])
    top = ranked[:a.top]
    no_details = sum(1 for v in vids if not v.get("details_fetched"))
    report = {"generated": C.now(), "for": a.for_, "theme": theme, "weights": dict(zip(
        ("technical", "story", "short_form", "source", "theme"), w)), "candidates": top,
        "note": "Scores are measured proxies to order the conversation, not editorial verdicts. Story and emotional "
                "value need the director and, with permission, a look at the film."}
    stamp = dt.date.today().strftime("%Y%m%d")
    C.write_json(folder / "recommendations" / f"{a.for_}-{stamp}.json", report)
    if a.json:
        print(json.dumps(report, indent=1, ensure_ascii=False))
        return 0
    print(f"Top {len(top)} for {a.for_}{' on ' + ' '.join(theme) if theme else ''} "
          f"({len(ranked)} considered; evidence mostly {top[0]['evidence'] if top else 'n/a'})")
    for i, r in enumerate(top, 1):
        print(f"{i:2}. {r['id']}  {r.get('published') or '?'}  {mmss(r.get('duration')):>8}  score {r['score']:.2f}  "
              f"[{r['expected_improvement']} gain, {r['complexity']} effort]  {(r.get('title') or '')[:60]}")
        for reason in r["reasons"][:4]:
            print(f"      + {reason}")
        for risk in r["risks"]:
            print(f"      ! {risk}")
    if no_details:
        print(f"\n{no_details} videos have no details yet (dates, resolution, chapters): "
              f"`discover ... --details {no_details}` sharpens the ranking (metadata only, nothing downloaded).")
    print("Next levels: lightweight preview analysis (`yt_acquire.py fetch ID --quality proxy`, then `remaster.py assess`), "
          "deep analysis of a selected film, then remastering.")
    return 0


# ---------------------------------------------------------------- selection, rights, status

def cmd_select(a):
    folder = C.find_archive(a.archive)
    man = C.load_archive(folder)
    root = C.project_root(a.project)
    sel_path = C.remaster_dir(root) / "selection.json"
    sel = C.read_json(sel_path, {"archive": str(folder), "videos": []})
    for vid in a.video_ids:
        C.valid_video_id(vid)
        if vid not in man["videos"]:
            print(f"{vid} is not in the archive; discover it first", file=sys.stderr)
            return 1
        if vid not in [v["id"] for v in sel["videos"]]:
            r = man["videos"][vid]
            sel["videos"].append({"id": vid, "title": r.get("title"), "published": r.get("published"),
                                  "duration": r.get("duration"), "selected": C.now()})
    sel["archive"] = str(folder)
    C.write_json(sel_path, sel)
    print(f"selected {len(sel['videos'])} video(s) for {root.name}: {sel_path}")
    return 0


def cmd_rights(a):
    """Authorisation is scoped to channels: the ones given with --channel, or the single channel the archive holds."""
    folder = C.find_archive(a.archive)
    with C.locked(folder):
        man = C.load_archive(folder)
        present = sorted({v["channel_id"] for v in man["videos"].values() if v.get("channel_id")})
        chans = a.channel or present
        if not chans:
            print("no channel known yet: run discover with details first, or pass --channel UC…", file=sys.stderr)
            return 1
        if not a.channel and len(present) > 1:
            print("this archive holds several channels; name the ones this authorisation covers with --channel:\n  "
                  + "\n  ".join(present), file=sys.stderr)
            return 1
        man["rights"] = {"basis": a.basis, "note": a.note, "recorded": C.now(), "channel_ids": chans}
        C.save_archive(folder, man)
    C.log_event(folder, "rights", basis=a.basis, channels=len(chans))
    print(f"recorded: acquisition from {len(chans)} channel(s) in {folder.name} is authorised as {a.basis} ({a.note})")
    return 0


def cmd_status(a):
    print(f"yt-dlp: {C.tool_version('yt-dlp') or 'not installed (optional)'}")
    print(f"YouTube Data API key: {'configured' if api_key() else 'not configured (optional)'}")
    print(f"ffmpeg: {C.tool_version('ffmpeg') or 'not installed'}")
    try:
        folder = C.find_archive(a.archive)
    except SystemExit as e:
        print(e)
        return 0
    man = C.load_archive(folder)
    vids = man["videos"].values()
    print(f"archive {folder}: {len(man['videos'])} videos, {sum(1 for v in vids if v.get('details_fetched'))} with details, "
          f"rights: {man['rights']['basis'] if man.get('rights') else 'not recorded'}")
    for s in man["sources"]:
        print(f"  {s['key']}: {s.get('entries_seen', 0)} entries, last scan {s.get('last_scan')}, "
              f"{'complete' if s.get('complete') else s.get('stopped', 'partial')}"
              f"{', ' + str(len(s['errors'])) + ' error(s)' if s.get('errors') else ''}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover")
    d.add_argument("inputs", nargs="*")
    d.add_argument("--from-file"); d.add_argument("--archive"); d.add_argument("--name")
    d.add_argument("--backend", default="auto", choices=["auto", "ytdlp", "api", "json"])
    d.add_argument("--from-json"); d.add_argument("--tabs", default="videos")
    d.add_argument("--page-size", type=int, default=50); d.add_argument("--limit", type=int, default=0)
    d.add_argument("--incremental", action="store_true"); d.add_argument("--details", type=int, default=50)
    d.add_argument("--refresh", action="store_true"); d.add_argument("--thumbnails", action="store_true")
    for name in ("list", "recommend"):
        s = sub.add_parser(name)
        s.add_argument("--archive"); s.add_argument("--json", action="store_true")
        if name == "list":
            s.add_argument("--query"); s.add_argument("--any"); s.add_argument("--year", type=int)
            s.add_argument("--after"); s.add_argument("--before")
            s.add_argument("--min-duration"); s.add_argument("--max-duration")
            s.add_argument("--max-height", type=int); s.add_argument("--kind", choices=["video", "short", "live"])
            s.add_argument("--sort", default="newest", choices=["oldest", "newest", "longest", "shortest", "views", "title"])
            s.add_argument("--limit", type=int, default=0); s.add_argument("--show-description", action="store_true")
        else:
            s.add_argument("--for", dest="for_", default="remaster", choices=list(WEIGHTS))
            s.add_argument("--theme"); s.add_argument("--top", type=int, default=10)
    s = sub.add_parser("show"); s.add_argument("video_id"); s.add_argument("--archive")
    s = sub.add_parser("select"); s.add_argument("video_ids", nargs="+"); s.add_argument("--project", required=True)
    s.add_argument("--archive")
    s = sub.add_parser("rights"); s.add_argument("--basis", required=True, choices=["owner", "licence", "permission"])
    s.add_argument("--note", required=True); s.add_argument("--archive")
    s.add_argument("--channel", action="append", help="channel ID (UC…) covered; repeat for several")
    s = sub.add_parser("status"); s.add_argument("--archive")
    a = ap.parse_args(argv)
    if a.cmd == "discover" and a.page_size < 1:
        ap.error("--page-size must be at least 1")
    try:
        return {"discover": cmd_discover, "list": cmd_list, "show": cmd_show, "recommend": cmd_recommend,
                "select": cmd_select, "rights": cmd_rights, "status": cmd_status}[a.cmd](a)
    except C.InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
