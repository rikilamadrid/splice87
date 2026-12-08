#!/usr/bin/env python3
"""Shared helpers for the YouTube archive and remastering tools (SPLICE87 skill). Standard library only.

Not a command: yt_archive.py, yt_acquire.py and remaster.py import it. It holds the pieces that must
behave identically in all three:

- YouTube input parsing and validation (video, playlist, channel, handle, collections). Raw user strings
  are never passed to a subprocess: every URL handed to yt-dlp is rebuilt from a validated identifier.
- Optional dependency detection (yt-dlp, ffmpeg/ffprobe) with install guidance.
- The safe yt-dlp invocation: argument lists only, `--ignore-config` (a user config cannot add browser
  cookies or other options), `--no-cookies-from-browser`, no shell.
- Archive manifests: location, locking, atomic writes, the structured log (no secrets, no descriptions).
- Project-root validation (same rule as session.py) and the project's remaster folder layout.
- Redaction of API keys from any text that might be printed or logged.

    python3 scripts/yt_common.py --help
"""
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
import urllib.parse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from splice_home import data_home  # noqa: E402

SCHEMA = 1
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
PLAYLIST_ID_RE = re.compile(r"^(?:PL|UU|LL|FL|OL|RD|UL|PU|EL|CL|SP|TL)[A-Za-z0-9_-]{8,64}$")
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
HANDLE_RE = re.compile(r"^@?([\w.\-·]{3,30})$", re.U)
LEGACY_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,100}$")
YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be",
            "youtube-nocookie.com", "www.youtube-nocookie.com"}
CHANNEL_TABS = ("videos", "shorts", "streams")
SOURCE_DIR = "00 - Source"            # a permanent-source folder for storage.py (never deleted by housekeeping)
SOURCE_DIR_RE = re.compile(r"^\d+\s*-\s*(footage|photo|photograph|photography|music|audio|source)", re.I)
SOURCE_PRIORITY = {"original": 1, "project": 2, "master": 2, "takeout": 3, "studio": 3, "youtube": 4, "proxy": 9}
SECRET_ENV = ("FILM_EDITOR_YOUTUBE_API_KEY", "YOUTUBE_API_KEY")
STRIP_FIELDS = re.compile(r"^__|forwarded|cookie|http_headers", re.I)


class InputError(ValueError):
    """A YouTube input that is not acceptable; the message says why and what is accepted."""


# ---------------------------------------------------------------- input parsing

def parse_input(raw):
    """Parse one YouTube input. Returns {"kind": video|playlist|channel, "id", "url", "tab", "input"}.

    Accepts watch/shorts/live/embed/youtu.be URLs, playlist URLs, /channel/UC…, /@handle, /c/ and /user/
    URLs (optionally with a /videos, /shorts or /streams tab), a bare @handle, a bare 11-character video
    ID or a bare playlist ID. Rejects other hosts, credentials in URLs, non-http(s) schemes and control
    characters. The returned "url" is canonical and rebuilt from the identifier."""
    if not isinstance(raw, str):
        raise InputError("input must be text")
    s = raw.strip()
    if not s or len(s) > 2048 or any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise InputError(f"not a YouTube input: {raw[:60]!r}")
    if s.startswith("@"):
        return _channel_handle(s[1:], None, raw)
    if VIDEO_ID_RE.match(s):
        return _video(s, raw)
    if PLAYLIST_ID_RE.match(s):
        return _playlist(s, raw)
    if CHANNEL_ID_RE.match(s):
        return _channel("channel", s, None, raw)
    if "://" not in s and re.match(r"^(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/", s, re.I):
        s = "https://" + s
    u = urllib.parse.urlsplit(s)
    if u.scheme.lower() not in ("http", "https"):
        raise InputError(f"only YouTube web addresses, @handles or IDs are accepted, not {u.scheme or 'this'}: {raw[:80]!r}")
    if u.username or u.password:
        raise InputError("a URL with credentials is not accepted")
    host = (u.hostname or "").lower()
    if host not in YT_HOSTS:
        raise InputError(f"not a YouTube address (host {host!r}); accepted hosts: youtube.com, youtu.be")
    q = urllib.parse.parse_qs(u.query)
    parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
    if host.endswith("youtu.be"):
        if parts and VIDEO_ID_RE.match(parts[0]):
            return _video(parts[0], raw)
        raise InputError(f"youtu.be link without a valid video ID: {raw[:80]!r}")
    if not parts:
        raise InputError(f"YouTube address without a video, playlist or channel: {raw[:80]!r}")
    head = parts[0].lower()
    if head == "watch":
        vid = (q.get("v") or [""])[0]
        if VIDEO_ID_RE.match(vid):
            return _video(vid, raw)
        raise InputError(f"watch link without a valid video ID: {raw[:80]!r}")
    if head in ("shorts", "live", "embed", "v", "e") and len(parts) > 1:
        if VIDEO_ID_RE.match(parts[1]):
            return _video(parts[1], raw)
        raise InputError(f"/{head}/ link without a valid video ID: {raw[:80]!r}")
    if head == "playlist":
        lid = (q.get("list") or [""])[0]
        if PLAYLIST_ID_RE.match(lid):
            return _playlist(lid, raw)
        raise InputError(f"playlist link without a valid list ID: {raw[:80]!r}")
    tab = parts[-1].lower() if parts[-1].lower() in CHANNEL_TABS + ("featured", "playlists", "community") else None
    if tab in ("featured", "playlists", "community"):
        tab = None
    if parts[0].startswith("@"):
        return _channel_handle(parts[0][1:], tab, raw)
    if head == "channel" and len(parts) > 1:
        if CHANNEL_ID_RE.match(parts[1]):
            return _channel("channel", parts[1], tab, raw)
        raise InputError(f"/channel/ link without a valid channel ID: {raw[:80]!r}")
    if head in ("c", "user") and len(parts) > 1:
        if LEGACY_NAME_RE.match(parts[1]):
            return _channel(head, parts[1], tab, raw)
        raise InputError(f"/{head}/ link with an invalid name: {raw[:80]!r}")
    raise InputError(f"unrecognised YouTube address: {raw[:80]!r} (use a video, playlist, channel or @handle URL)")


def _video(vid, raw):
    return {"kind": "video", "id": vid, "url": f"https://www.youtube.com/watch?v={vid}", "tab": None, "input": raw}


def _playlist(lid, raw):
    return {"kind": "playlist", "id": lid, "url": f"https://www.youtube.com/playlist?list={lid}", "tab": None,
            "input": raw}


def _channel_handle(handle, tab, raw):
    m = HANDLE_RE.match(handle)
    if not m:
        raise InputError(f"invalid channel handle: {raw[:80]!r} (3-30 letters, digits, '.', '_' or '-')")
    h = unicodedata.normalize("NFC", m.group(1))
    return _channel("handle", h, tab, raw)


def _channel(style, ident, tab, raw):
    base = {"handle": f"https://www.youtube.com/@{urllib.parse.quote(ident)}",
            "channel": f"https://www.youtube.com/channel/{ident}",
            "c": f"https://www.youtube.com/c/{ident}", "user": f"https://www.youtube.com/user/{ident}"}[style]
    key = f"@{ident}" if style == "handle" else (ident if style == "channel" else f"{style}/{ident}")
    return {"kind": "channel", "id": key, "url": base, "tab": tab, "input": raw, "style": style}


def channel_tab_url(parsed, tab):
    if tab not in CHANNEL_TABS:
        raise InputError(f"unknown channel tab {tab!r}; use one of {', '.join(CHANNEL_TABS)}")
    return f"{parsed['url']}/{tab}"


def parse_inputs(items, from_file=None):
    """Parse several inputs (and an optional file, one per line, # comments). Duplicates collapse;
    invalid lines are returned as errors rather than aborting the whole collection."""
    raw = list(items or [])
    if from_file:
        for line in Path(from_file).read_text().splitlines():
            line = line.split("#", 1)[0].strip() if not line.strip().startswith("http") else line.strip()
            if line:
                raw.append(line)
    seen, ok, errors = set(), [], []
    for r in raw:
        try:
            p = parse_input(r)
        except InputError as e:
            errors.append(str(e))
            continue
        key = (p["kind"], p["id"], p.get("tab"))
        if key not in seen:
            seen.add(key)
            ok.append(p)
    return ok, errors


def valid_video_id(vid):
    if not isinstance(vid, str) or not VIDEO_ID_RE.match(vid):
        raise InputError(f"not a YouTube video ID: {str(vid)[:40]!r}")
    return vid


# ---------------------------------------------------------------- dependencies and subprocess safety

INSTALL = {
    "yt-dlp": "yt-dlp is optional and not installed. Install it yourself if you want YouTube discovery or "
              "acquisition: `brew install yt-dlp` (macOS) or `python3 -m pip install --user yt-dlp`. "
              "YouTube extraction also needs a JavaScript runtime that yt-dlp supports (for example `brew install deno`). "
              "Without it: use --backend api with a YouTube Data API key for metadata, --from-json for saved metadata, "
              "or `yt_acquire.py import` for files you already have (YouTube Studio, Google Takeout, masters).",
    "ffmpeg": "missing dependency: ffmpeg (install ffmpeg, e.g. `brew install ffmpeg`)",
    "ffprobe": "missing dependency: ffprobe (install ffmpeg, e.g. `brew install ffmpeg`)",
}


def which(tool):
    env = os.environ.get("FILM_EDITOR_YTDLP") if tool == "yt-dlp" else None
    if env:
        return env if os.path.isfile(env) and os.access(env, os.X_OK) else None
    return shutil.which(tool)


def need(tool):
    if not which(tool):
        sys.exit(INSTALL.get(tool, f"missing dependency: {tool}"))
    return which(tool)


def tool_version(tool):
    exe = which(tool)
    if not exe:
        return None
    flag = "--version" if tool == "yt-dlp" else "-version"
    try:
        p = subprocess.run([exe, flag], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        return (p.stdout or p.stderr).strip().splitlines()[0][:80] if (p.stdout or p.stderr).strip() else None
    except (OSError, subprocess.SubprocessError):
        return None


YTDLP_SAFE = ["--ignore-config", "--no-cookies-from-browser", "--no-update", "--no-warnings"]


def ytdlp_cmd(*args, url):
    """A yt-dlp argument list. `url` must come from parse_input()/canonical builders, never raw input."""
    if not re.match(r"^https://www\.youtube\.com/(watch\?v=|playlist\?list=|@|channel/|c/|user/)", url):
        raise InputError(f"refusing to pass a non-canonical URL to yt-dlp: {url[:80]!r}")
    return [need("yt-dlp"), *YTDLP_SAFE, *map(str, args), "--", url]


def run_json(cmd, timeout=600):
    """Run a command that prints one JSON document. Returns (data, error_text)."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout} s"
    except OSError as e:
        return None, str(e)
    if p.returncode != 0:
        return None, redact(classify_ytdlp_error(p.stderr))
    try:
        return json.loads(p.stdout), None
    except json.JSONDecodeError:
        return None, "the tool printed no JSON"


def classify_ytdlp_error(stderr):
    """A short, actionable message from yt-dlp's stderr (never the whole log)."""
    text = (stderr or "").strip()
    low = text.lower()
    rules = [
        ("private video", "private video: sign-in would be required. Use a YouTube Studio or Google Takeout download "
                          "with `yt_acquire.py import` (authentication is never bypassed)."),
        ("sign in to confirm your age", "age-restricted: needs sign-in, which this tool does not do. Use a Studio/Takeout download."),
        ("members-only", "members-only content: not accessible without authentication. Use a Studio/Takeout download."),
        ("drm", "DRM-protected: refused. Use the creator's own master or archive download."),
        ("video unavailable", "video unavailable (removed, region-blocked or private)."),
        ("this channel does not exist", "channel not found: check the handle or URL."),
        ("does not exist", "not found: check the URL."),
        ("http error 429", "rate-limited by YouTube (HTTP 429): wait and retry later, with a smaller --page-size."),
        ("sign in to confirm you", "YouTube asked for sign-in to confirm you are not a bot. Wait and retry later; "
                                   "this tool does not use browser cookies."),
        ("unable to download", "download failed (network): retry; partial files are resumed."),
        ("no supported javascript runtime", "yt-dlp needs a JavaScript runtime for YouTube (for example deno)."),
    ]
    for needle, msg in rules:
        if needle in low:
            return msg
    last = [ln for ln in text.splitlines() if ln.strip()][-1:] or ["unknown error"]
    return last[0][-300:]


def redact(text):
    out = str(text)
    for name in SECRET_ENV:
        v = os.environ.get(name)
        if v and len(v) >= 8:
            out = out.replace(v, "[redacted]")
    out = re.sub(r"([?&]key=)[^&\s]+", r"\1[redacted]", out)
    out = re.sub(r"\bAIza[0-9A-Za-z_-]{20,}", "[redacted]", out)
    return out


# ---------------------------------------------------------------- files

def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def slug(text, maxlen=60):
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    t = re.sub(r"[^A-Za-z0-9]+", "-", t).strip("-").lower()
    return (t[:maxlen].strip("-") or "archive")


def write_json(path, data):
    """Atomic JSON write (temporary file in the same folder, then rename)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False, sort_keys=False) + "\n")
    os.replace(tmp, path)


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


@contextlib.contextmanager
def locked(folder):
    """An exclusive advisory lock on FOLDER/.lock while a manifest is read-modify-written."""
    import fcntl
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def sha256(path, chunk=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(chunk), b""):
            h.update(b)
    return h.hexdigest()


def next_version(folder, stem, ext):
    """`stem_v01.ext`, `stem_v02.ext`, … : the first name that does not exist (never overwrite)."""
    folder = Path(folder)
    n = 1
    while (folder / f"{stem}_v{n:02d}{ext}").exists():
        n += 1
    return folder / f"{stem}_v{n:02d}{ext}"


def log_event(folder, event, **fields):
    """Append one structured line to FOLDER/log.jsonl. Only counts, IDs and states: no descriptions, keys or cookies."""
    rec = {"ts": now(), "event": event}
    for k, v in fields.items():
        if isinstance(v, str):
            v = redact(v)[:300]
        rec[k] = v
    Path(folder).mkdir(parents=True, exist_ok=True)
    with open(Path(folder) / "log.jsonl", "a") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- archives

def home():
    """FILM_EDITOR_HOME, read at call time (never captured at import, so tests and callers can set it)."""
    return data_home()


def archives_root():
    return home() / "archives" / "youtube"


def archive_dir(arg=None, name=None):
    """--archive DIR wins; otherwise FILM_EDITOR_HOME/archives/youtube/<slug(name)>."""
    if arg:
        return Path(arg).expanduser().resolve()
    if not name:
        raise InputError("give --archive DIR or a name for the archive")
    return archives_root() / slug(name)


def load_archive(folder):
    folder = Path(folder)
    data = read_json(folder / "archive.json")
    if data is None:
        return {"schema": SCHEMA, "kind": "film-editor/youtube-archive", "name": folder.name, "created": now(),
                "updated": None, "rights": None, "sources": [], "videos": {}}
    if data.get("kind") != "film-editor/youtube-archive":
        raise SystemExit(f"{folder / 'archive.json'} is not a SPLICE87 YouTube archive manifest")
    return data


def save_archive(folder, data):
    data["updated"] = now()
    write_json(Path(folder) / "archive.json", data)


def find_archive(arg=None):
    """Resolve --archive, or the only archive under FILM_EDITOR_HOME, or explain the choice."""
    if arg:
        p = Path(arg).expanduser()
        if not (p / "archive.json").exists():
            raise SystemExit(f"no archive manifest at {p} (run yt_archive.py discover first)")
        return p.resolve()
    found = sorted(archives_root().glob("*/archive.json")) if archives_root().exists() else []
    if len(found) == 1:
        return found[0].parent
    if not found:
        raise SystemExit("no YouTube archive yet: run `yt_archive.py discover <channel, playlist or video>` first")
    raise SystemExit("several archives exist; choose one with --archive:\n  " + "\n  ".join(str(f.parent) for f in found))


def details_path(folder, vid):
    return Path(folder) / "details" / f"{valid_video_id(vid)}.json"


def clean(obj):
    """Drop internal or sensitive fields (yt-dlp's forwarded-IP, headers, cookies) from nested metadata."""
    if isinstance(obj, dict):
        return {k: clean(v) for k, v in obj.items() if not STRIP_FIELDS.search(str(k))}
    if isinstance(obj, list):
        return [clean(v) for v in obj]
    return obj


# ---------------------------------------------------------------- projects

def project_root(path):
    """A film project root: an existing folder holding a .prproj or a CLAUDE.md, never a footage/source folder."""
    p = Path(path).expanduser().resolve()
    if not p.is_dir() or "footage" in p.name.lower() or SOURCE_DIR_RE.match(p.name) or not (
            list(p.glob("*.prproj")) or (p / "CLAUDE.md").exists()):
        raise SystemExit(f"not a film project root (no .prproj or CLAUDE.md, or a footage/source folder): {p}")
    return p


def remaster_dir(root, vid=None):
    base = Path(root) / ".film-editor" / "remaster"
    return base / valid_video_id(vid) if vid else base


def inside(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def main():
    print(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
