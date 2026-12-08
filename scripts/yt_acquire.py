#!/usr/bin/env python3
"""Source recovery and authorised acquisition for published videos (SPLICE87 skill).

Standard library + ffmpeg/ffprobe; yt-dlp only for `fetch` (optional, user-installed). Source priority, best first:
  1 original camera footage   2 original editing project or master export   3 creator archive download
  (YouTube Studio, Google Takeout)   4 authorised YouTube download   (9 low-resolution proxy, analysis only)
A YouTube download is a re-encoded delivery copy, never the master: provenance records it as such.

Commands:
  fetch VIDEO_ID --project ROOT [--archive DIR] [--quality best|compatible|proxy] [--max-height H] [--hdr]
        [--captions LANGS] [--thumbnail] [--verify quick|full] [--retries 3] [--rights owner|licence|permission
        --note TEXT] [--dry-run]
      Downloads the highest-quality authorised streams with yt-dlp WITHOUT re-encoding (separate streams are
      remuxed into mp4, or mkv when the codecs need it) into ROOT/00 - Source/youtube/<id>/, verifies the file
      (probe, duration against the metadata, decode test, sha256), writes provenance.json and makes the media
      read-only. Resumable (partial files are continued), idempotent (a verified copy is never fetched twice),
      never overwrites. Refuses DRM, live, private, members-only or sign-in-only videos and never uses browser
      cookies. --quality proxy writes a small analysis proxy to the archive's proxies/ folder (no project needed).
      Requires a recorded authorisation: `yt_archive.py rights` for the archive, or --rights/--note here.
  yt_acquire.py import PATH --video-id ID --project ROOT --kind original|project|master|takeout|studio [--copy] [--note TEXT]
      Registers a source you already have. By default it is referenced in place (hashed, never moved); --copy
      makes an APFS clone (or a verified copy) under ROOT/00 - Source/recovered/<id>/<kind>/, read-only.
  find-sources VIDEO_ID --project ROOT --search DIR [DIR ...] [--reference FILE] [--archive DIR]
        [--max-files 20000] [--fingerprint-top 40]
      Read-only search of local archives you name for the original master, project files and camera footage:
      dates, filenames, durations, then visual (frame dHash) and audio (loudness envelope) fingerprints against
      the acquired copy. Writes .film-editor/remaster/<id>/source-candidates.{json,md}. Nothing is moved.
  status VIDEO_ID --project ROOT        every registered source in priority order, and the best one
  verify VIDEO_ID --project ROOT        re-hash registered files against their provenance (intact/modified/missing)

Exit codes: 0 ok, 1 error, 3 refused (rights, DRM, authentication, would overwrite), 4 verification failed.
"""
import argparse
import array
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import yt_common as C  # noqa: E402
import storage  # noqa: E402

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mts", ".m2ts", ".mxf", ".avi", ".mkv", ".mpg", ".3gp", ".webm", ".dv", ".wmv"}
PROJECT_EXT = {".prproj", ".fcpxml", ".fcpbundle", ".drp", ".aep", ".veg", ".kdenlive", ".mlt", ".imovielibrary",
               ".imovieproject", ".wlmp", ".rpp", ".xml", ".edl"}
SKIP_DIRS = {".git", ".Trash", "Library", "node_modules", "__pycache__", ".film-editor", "Media Cache Files",
             "Peak Files", "Adobe Premiere Pro Auto-Save", "Adobe Premiere Pro Video Previews"}
MP4_VIDEO = ("avc1", "avc3", "hev1", "hvc1", "av01")
MP4_AUDIO = ("mp4a", "aac")
REFUSE_AVAIL = {"private", "needs_auth", "subscriber_only", "premium_only"}


# ---------------------------------------------------------------- format selection (pure, tested)

def _codec(f, key):
    return str(f.get(key) or "none").split(".")[0].lower()


def choose_formats(formats, policy="best", max_height=None, hdr=False):
    """Choose streams without re-encoding. Returns {"selector", "video", "audio", "container", "notes"}.

    best:       highest resolution, then frame rate, then bitrate; SDR unless hdr=True (HDR is kept only on request,
                because Rec.709 delivery needs a deliberate tone-map). Best audio by bitrate, original language first.
    compatible: H.264 + AAC (imports into Premiere directly), highest available within that.
    proxy:      the smallest stream at or above 360p (analysis only)."""
    notes = []
    if any(f.get("has_drm") for f in formats):
        notes.append("some formats are DRM-protected and were excluded")
    fs = [f for f in formats if not f.get("has_drm") and str(f.get("protocol") or "https").startswith(("https", "http", "m3u8"))]
    video_only = [f for f in fs if _codec(f, "vcodec") != "none" and _codec(f, "acodec") == "none" and f.get("height")]
    muxed = [f for f in fs if _codec(f, "vcodec") != "none" and _codec(f, "acodec") != "none" and f.get("height")]
    audio = [f for f in fs if _codec(f, "acodec") != "none" and _codec(f, "vcodec") == "none"]
    if max_height:
        video_only = [f for f in video_only if f["height"] <= max_height]
        muxed = [f for f in muxed if f["height"] <= max_height]
    is_hdr = lambda f: str(f.get("dynamic_range") or "SDR").upper() not in ("SDR", "NONE")  # noqa: E731
    if policy == "compatible":
        video_only = [f for f in video_only if _codec(f, "vcodec").startswith("avc")]
        muxed = [f for f in muxed if _codec(f, "vcodec").startswith("avc") and _codec(f, "acodec").startswith("mp4a")]
        audio = [f for f in audio if _codec(f, "acodec").startswith("mp4a")]
    if not hdr:
        sdr = [f for f in video_only if not is_hdr(f)]
        if len(sdr) < len(video_only):
            notes.append("HDR streams exist; SDR chosen (pass --hdr to keep HDR and tone-map deliberately)")
        video_only = sdr or video_only
    vkey = lambda f: (f["height"], f.get("fps") or 0, f.get("tbr") or f.get("vbr") or 0)  # noqa: E731
    note = lambda f: (str(f.get("format_note") or "") + " " + str(f.get("format_id") or "")).lower()  # noqa: E731
    akey = lambda f: ("drc" not in note(f),  # noqa: E731  (dynamic-range-compressed variants lose dynamics)
                      "original" in note(f) or not f.get("language"), "dubbed" not in note(f),
                      f.get("abr") or f.get("tbr") or 0)
    if policy == "proxy":
        pool = [f for f in video_only + muxed if f["height"] >= 360] or video_only + muxed
        v = min(pool, key=lambda f: (f["height"], f.get("tbr") or 0), default=None)
        a = min(audio, key=lambda f: f.get("abr") or 0, default=None) if v in video_only else None
    else:
        v = max(video_only, key=vkey, default=None)
        a = max(audio, key=akey, default=None)
        if v and a and _codec(v, "vcodec").startswith(MP4_VIDEO) and not _codec(a, "acodec").startswith(MP4_AUDIO):
            # an AAC stream of (almost) the same bitrate keeps the file in MP4, which Premiere imports directly
            alt = [f for f in audio if _codec(f, "acodec").startswith("mp4a") and akey(f)[:3] == akey(a)[:3]
                   and (f.get("abr") or 0) >= 0.95 * (a.get("abr") or 0)]
            if alt:
                a = max(alt, key=akey)
        mv = max(muxed, key=vkey, default=None)
        if mv and (not v or not a or vkey(mv)[:2] >= vkey(v)[:2]):
            v, a = mv, None
    if not v:
        raise ValueError(f"no downloadable video stream matches the policy {policy!r}"
                         + (f" at or below {max_height}p" if max_height else ""))
    if v in video_only and not a:
        notes.append("no separate audio stream: the file will be silent")
    selector = f"{v['format_id']}+{a['format_id']}" if a else str(v["format_id"])
    vc, ac = _codec(v, "vcodec"), _codec(a, "acodec") if a else _codec(v, "acodec")
    container = "mp4" if vc.startswith(MP4_VIDEO) and (ac == "none" or ac.startswith(MP4_AUDIO)) else "mkv"
    if container == "mkv":
        notes.append(f"{vc}/{ac} kept as-is in Matroska (no re-encode). Premiere may need a mezzanine: "
                     "make one only if needed, as a derived file, never in place of this one")
    return {"selector": selector, "container": container, "notes": notes,
            "video": {k: v.get(k) for k in ("format_id", "vcodec", "acodec", "width", "height", "fps", "tbr", "dynamic_range")},
            "audio": {k: a.get(k) for k in ("format_id", "acodec", "abr", "asr", "audio_channels", "language")} if a else None}


# ---------------------------------------------------------------- media checks

def ffprobe(path):
    p = subprocess.run([C.need("ffprobe"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        return None
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        return None


def probe_summary(j):
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in j.get("streams", []) if s.get("codec_type") == "audio"), None)
    def frac(s):
        try:
            n, d = str(s).split("/")
            return round(float(n) / float(d), 3) if float(d) else None
        except (ValueError, ZeroDivisionError):
            return None
    return {"duration": float(j.get("format", {}).get("duration") or 0), "container": j.get("format", {}).get("format_name"),
            "bit_rate": int(j.get("format", {}).get("bit_rate") or 0),
            "video": None if not v else {"codec": v.get("codec_name"), "width": v.get("width"), "height": v.get("height"),
                                         "fps": frac(v.get("avg_frame_rate")) or frac(v.get("r_frame_rate")),
                                         "pix_fmt": v.get("pix_fmt"),
                                         "color": {k: v.get(k) for k in ("color_range", "color_space", "color_transfer", "color_primaries")}},
            "audio": None if not a else {"codec": a.get("codec_name"), "channels": a.get("channels"),
                                         "sample_rate": int(a.get("sample_rate") or 0)}}


def decode_errors(path, start=None, seconds=None):
    cmd = [C.need("ffmpeg"), "-nostdin", "-v", "error"]
    if start is not None:
        cmd += ["-ss", f"{max(0, start):.3f}"]
    cmd += ["-i", str(path)]
    if seconds is not None:
        cmd += ["-t", f"{seconds:.3f}"]
    cmd += ["-map", "0:v:0?", "-map", "0:a:0?", "-f", "null", "-"]
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    errs = [ln for ln in p.stderr.splitlines() if ln.strip()]
    return (["ffmpeg exit %d" % p.returncode] if p.returncode else []) + errs[:5]


def verify_media(path, expected_duration=None, mode="quick", expect_audio=True):
    """-> (ok, checks, summary). Detects truncated, partial or corrupt files."""
    checks = []
    path = Path(path)
    if not path.exists() or path.stat().st_size == 0:
        return False, [{"check": "exists", "ok": False}], None
    if path.suffix in (".part", ".ytdl") or path.with_name(path.name + ".part").exists():
        checks.append({"check": "no partial download", "ok": False})
    j = ffprobe(path)
    if not j:
        return False, checks + [{"check": "probe", "ok": False, "detail": "ffprobe cannot read the file"}], None
    s = probe_summary(j)
    checks.append({"check": "video stream", "ok": s["video"] is not None})
    if expect_audio:
        checks.append({"check": "audio stream", "ok": s["audio"] is not None})
    if expected_duration:
        tol = max(1.5, 0.01 * expected_duration)
        checks.append({"check": "duration matches metadata", "ok": abs(s["duration"] - expected_duration) <= tol,
                       "detail": f"{s['duration']:.2f} s vs {expected_duration:.2f} s (±{tol:.1f})"})
    if mode == "full":
        errs = decode_errors(path)
        checks.append({"check": "full decode", "ok": not errs, "detail": "; ".join(errs)[:300]})
    elif mode == "quick":
        d = s["duration"]
        errs = decode_errors(path, 0, min(5, d)) + (decode_errors(path, max(0, d - 5), 5) if d > 10 else [])
        checks.append({"check": "decode head and tail", "ok": not errs, "detail": "; ".join(errs)[:300]})
    return all(c["ok"] for c in checks), checks, s


# ---------------------------------------------------------------- ledgers

def ledger_path(root, vid):
    return C.remaster_dir(root, vid) / "sources.json"


def register(root, vid, entry):
    path = ledger_path(root, vid)
    with C.locked(path.parent):
        led = C.read_json(path, {"video_id": vid, "sources": []})
        led["sources"] = [s for s in led["sources"] if s["path"] != entry["path"]] + [entry]
        led["sources"].sort(key=lambda s: (C.SOURCE_PRIORITY.get(s["kind"], 9), s.get("recorded", "")))
        C.write_json(path, led)
    return led


def note_in_archive(archive, vid, kind, path):
    if not archive:
        return
    try:
        folder = C.find_archive(archive)
    except SystemExit:
        return
    with C.locked(folder):
        man = C.load_archive(folder)
        rec = man["videos"].get(vid)
        if rec is None:
            return
        loc = rec.setdefault("local", {"kinds": [], "paths": []})
        if kind not in loc["kinds"]:
            loc["kinds"].append(kind)
        if str(path) not in loc["paths"]:
            loc["paths"].append(str(path))
        C.save_archive(folder, man)


def make_readonly(path):
    try:
        os.chmod(path, 0o444)
    except OSError:
        pass


# ---------------------------------------------------------------- fetch

def load_video(archive, vid):
    folder = C.find_archive(archive)
    man = C.load_archive(folder)
    rec = man["videos"].get(vid)
    det = C.read_json(C.details_path(folder, vid))
    return folder, man, rec, det


def rights_for(man, a):
    if a.rights:
        if not a.note:
            raise SystemExit("--rights needs --note (for example 'my own channel' or 'CC BY 3.0, Blender Foundation')")
        return {"basis": a.rights, "note": a.note, "recorded": C.now(), "scope": "this fetch"}
    return man.get("rights")


def cmd_fetch(a):
    vid = C.valid_video_id(a.video_id)
    folder, man, rec, det = load_video(a.archive, vid)
    if rec is None:
        print(f"{vid} is not in the archive {folder.name}: run `yt_archive.py discover {vid} --archive {folder}` first",
              file=sys.stderr)
        return 1
    if not det or not det.get("formats"):
        print("no stream formats in the cached details (the Data API backend has none): re-run "
              f"`yt_archive.py discover {vid} --refresh` with yt-dlp installed", file=sys.stderr)
        return 1
    rights = rights_for(man, a)
    if rights and not a.rights and rights.get("channel_ids") is not None and rec.get("channel_id") not in rights["channel_ids"]:
        print(f"refused: the recorded authorisation covers {', '.join(rights['channel_ids'])}, not this video's channel "
              f"({rec.get('channel_id') or 'unknown: fetch its details first'}). Record it with `yt_archive.py rights "
              "--channel …` or pass --rights/--note for this video.", file=sys.stderr)
        return 3
    if not rights:
        print("refused: no authorisation recorded for downloading from this archive. If these are your own videos, or "
              "openly licensed, record it once: `yt_archive.py rights --basis owner|licence|permission --note \"...\"` "
              "(or pass --rights and --note).", file=sys.stderr)
        return 3
    if rec.get("drm") or rec.get("availability") in REFUSE_AVAIL or rec.get("live_status") in ("is_live", "is_upcoming"):
        print(f"refused: {vid} is {'DRM-protected' if rec.get('drm') else rec.get('availability') or rec.get('live_status')}. "
              "This tool never bypasses DRM or sign-in. Use your YouTube Studio download or Google Takeout and "
              "`yt_acquire.py import`.", file=sys.stderr)
        return 3
    try:
        choice = choose_formats(det["formats"], a.quality, a.max_height, a.hdr)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if a.quality == "proxy":
        dest = folder / "proxies" / vid
        root = None
    else:
        if not a.project:
            print("--project ROOT is required (sources live inside the film project)", file=sys.stderr)
            return 1
        root = C.project_root(a.project)
        dest = root / a.source_dir / "youtube" / vid
    prov_path = dest / ("provenance.json" if a.quality != "proxy" else "proxy.provenance.json")
    old = C.read_json(prov_path)
    if old:
        f = dest / old["file"]["name"]
        if f.exists() and f.stat().st_size == old["file"]["bytes"] and C.sha256(f) == old["file"]["sha256"]:
            print(f"already acquired and intact: {f} (sha256 {old['file']['sha256'][:12]}…)")
            if root:
                register(root, vid, source_entry("youtube", f, old, prov_path))
            return 0
        print(f"refused: {dest} holds an earlier acquisition that no longer matches its provenance. It is never "
              "overwritten; inspect it (`yt_acquire.py verify`) and move it aside yourself if it should be replaced.",
              file=sys.stderr)
        return 3
    if dest.exists() and any(p for p in dest.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXT):
        print(f"refused: {dest} already holds media without provenance; nothing is overwritten", file=sys.stderr)
        return 3
    staging = (root / ".film-editor" / "acquire" / vid) if root else (folder / "proxies" / ".staging" / vid)
    print(f"{vid}: {choice['video'].get('height')}p {choice['video'].get('vcodec')} "
          f"{choice['video'].get('fps') or ''} fps + {(choice['audio'] or {}).get('acodec', 'muxed audio')} "
          f"-> {choice['container']} (format {choice['selector']}, no re-encode)")
    for n in choice["notes"]:
        print("NOTE ", n)
    if a.dry_run:
        print(f"dry run: would download into {staging} and move to {dest}")
        return 0
    staging.mkdir(parents=True, exist_ok=True)
    args = ["-f", choice["selector"], "--no-playlist", "--continue", "--part", "--no-overwrites",
            "--retries", "10", "--fragment-retries", "10", "--merge-output-format", choice["container"],
            "-P", str(staging), "-o", "%(id)s.%(ext)s", "--print", "after_move:filepath", "--no-simulate", "--quiet"]
    if a.captions:
        args += ["--write-subs", "--write-auto-subs", "--sub-langs", a.captions, "--sub-format", "vtt/srt/best",
                 "-o", "subtitle:captions/%(id)s.%(ext)s"]
    if a.thumbnail:
        args += ["--write-thumbnail", "-o", "thumbnail:%(id)s.thumbnail.%(ext)s"]
    url = f"https://www.youtube.com/watch?v={vid}"
    out_file, err = None, None
    for attempt in range(1, a.retries + 1):
        p = subprocess.run(C.ytdlp_cmd(*args, url=url), capture_output=True, text=True, stdin=subprocess.DEVNULL)
        lines = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
        if p.returncode == 0 and lines and Path(lines[-1]).exists():
            out_file = Path(lines[-1])
            break
        err = C.redact(C.classify_ytdlp_error(p.stderr))
        C.log_event(folder, "fetch-attempt-failed", id=vid, attempt=attempt, error=err)
        print(f"attempt {attempt}/{a.retries} failed: {err}", file=sys.stderr)
        if any(w in err for w in ("refused", "private", "sign-in", "members-only", "DRM", "age-restricted")):
            break
        if attempt < a.retries:
            time.sleep(min(30, 2 ** attempt) * float(os.environ.get("FILM_EDITOR_BACKOFF", "1")))
    if not out_file:
        print(f"acquisition failed; partial data kept in {staging} and resumed on the next run", file=sys.stderr)
        return 1
    has_audio = bool(choice["audio"]) or str(choice["video"].get("acodec") or "none").split(".")[0] != "none"
    ok, checks, summary = verify_media(out_file, rec.get("duration"), a.verify, expect_audio=has_audio)
    if not ok:
        bad = staging / "failed"
        bad.mkdir(exist_ok=True)
        os.replace(out_file, C.next_version(bad, out_file.stem, out_file.suffix))
        print("verification FAILED; the file was moved to " + str(bad) + ":\n  " +
              "\n  ".join(f"{c['check']}: {c.get('detail', '')}" for c in checks if not c["ok"]), file=sys.stderr)
        return 4
    dest.mkdir(parents=True, exist_ok=True)
    final = dest / out_file.name
    if final.exists():
        print(f"refused: {final} appeared meanwhile; nothing overwritten", file=sys.stderr)
        return 3
    try:
        os.replace(out_file, final)
    except OSError:
        shutil.copy2(out_file, final)
        if C.sha256(final) != C.sha256(out_file):
            final.unlink()
            print("copy to the destination did not verify; source kept in staging", file=sys.stderr)
            return 4
        out_file.unlink()
    extras = []
    for sub in ("captions",):
        if (staging / sub).is_dir():
            (dest / sub).mkdir(exist_ok=True)
            for f in (staging / sub).iterdir():
                if not (dest / sub / f.name).exists():
                    os.replace(f, dest / sub / f.name)
                    extras.append(f"{sub}/{f.name}")
    for f in staging.glob(f"{vid}.thumbnail.*"):
        if not (dest / f.name).exists():
            os.replace(f, dest / f.name)
            extras.append(f.name)
    digest = C.sha256(final)
    prov = {"kind": "film-editor/provenance", "schema": 1, "video_id": vid,
            "source_type": "youtube" if a.quality != "proxy" else "proxy", "url": url,
            "title": rec.get("title"), "published": rec.get("published"), "acquired": C.now(),
            "tools": {"yt-dlp": C.tool_version("yt-dlp"), "ffmpeg": C.tool_version("ffmpeg")},
            "policy": {"quality": a.quality, "max_height": a.max_height, "hdr": a.hdr},
            "format": choice, "transcoded": False,
            "file": {"name": final.name, "bytes": final.stat().st_size, "sha256": digest},
            "extras": extras, "probe": summary,
            "verification": {"mode": a.verify, "ok": True, "checks": checks},
            "rights": rights, "licence_reported_by_youtube": rec.get("license"),
            "caveat": "YouTube delivery copy: re-encoded by the platform and not equivalent to the original master. "
                      "Search for originals (`yt_acquire.py find-sources`) before committing to a remaster."}
    C.write_json(prov_path, prov)
    make_readonly(final)
    make_readonly(prov_path)
    shutil.rmtree(staging, ignore_errors=True)
    if root:
        register(root, vid, source_entry("youtube", final, prov, prov_path))
        note_in_archive(str(folder), vid, "youtube", final)
    C.log_event(folder, "fetched", id=vid, quality=a.quality, bytes=final.stat().st_size, verified=a.verify)
    v = summary["video"] or {}
    print(f"acquired {final} ({final.stat().st_size / 1e6:.1f} MB, {v.get('width')}x{v.get('height')} "
          f"{v.get('codec')} {v.get('fps')} fps, {summary['duration']:.2f} s), verified ({a.verify}), sha256 {digest[:12]}…, "
          f"read-only; provenance: {prov_path}")
    return 0


def source_entry(kind, path, prov, prov_path):
    return {"kind": kind, "priority": C.SOURCE_PRIORITY.get(kind, 9), "path": str(path),
            "sha256": (prov.get("file") or {}).get("sha256"), "bytes": (prov.get("file") or {}).get("bytes"),
            "provenance": str(prov_path) if prov_path else None, "recorded": C.now()}


# ---------------------------------------------------------------- import

def clone_file(src, dst):
    """APFS clone (copy-on-write, no extra space) on macOS, else a byte copy. Never overwrites."""
    if dst.exists():
        raise FileExistsError(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        p = subprocess.run(["cp", "-c", "-n", "--", str(src), str(dst)], capture_output=True, text=True)
        if p.returncode == 0 and dst.exists():
            return "apfs-clone"
    shutil.copy2(src, dst)
    return "copy"


def cmd_import(a):
    vid = C.valid_video_id(a.video_id)
    root = C.project_root(a.project)
    given = Path(a.path).expanduser()
    if given.is_symlink():
        print("refusing a symbolic link: give the real file", file=sys.stderr)
        return 3
    src = given.resolve()
    if not src.exists():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    inventory = None
    if src.is_dir():
        if a.copy:
            print("--copy takes a single file; folders are registered in place (read-only, never moved)", file=sys.stderr)
            return 1
        files = [p for p in sorted(src.rglob("*")) if p.is_file() and not p.name.startswith(".")]
        inventory = {"files": len(files), "bytes": sum(p.stat().st_size for p in files),
                     "media": sum(1 for p in files if p.suffix.lower() in VIDEO_EXT)}
        entry = {"kind": a.kind, "priority": C.SOURCE_PRIORITY[a.kind], "path": str(src), "folder": True,
                 "inventory": inventory, "recorded": C.now(), "note": a.note, "mode": "reference"}
        register(root, vid, entry)
        print(f"registered folder {src} as {a.kind} ({inventory['media']} media files, {inventory['bytes'] / 1e9:.2f} GB), in place")
        return 0
    digest = C.sha256(src)
    target, mode = src, "reference"
    if a.copy:
        target = root / a.source_dir / "recovered" / vid / a.kind / src.name
        if target.exists():
            if C.sha256(target) == digest:
                print(f"already imported: {target}")
                mode = "existing"
            else:
                print(f"refused: {target} exists with different content; nothing overwritten", file=sys.stderr)
                return 3
        else:
            mode = clone_file(src, target)
            if C.sha256(target) != digest:
                target.unlink()
                print("the copy did not verify (sha256 differs); removed the copy, the source is untouched", file=sys.stderr)
                return 4
            make_readonly(target)
    summary = None
    if src.suffix.lower() in VIDEO_EXT:
        j = ffprobe(target)
        summary = probe_summary(j) if j else None
    prov = {"kind": "film-editor/provenance", "schema": 1, "video_id": vid, "source_type": a.kind,
            "origin_path": str(src), "imported": C.now(), "mode": mode, "note": a.note,
            "file": {"name": target.name, "bytes": target.stat().st_size, "sha256": digest}, "probe": summary,
            "transcoded": False}
    prov_path = C.remaster_dir(root, vid) / "provenance" / f"{a.kind}-{C.slug(src.stem, 40)}-{digest[:8]}.json"
    C.write_json(prov_path, prov)
    register(root, vid, {**source_entry(a.kind, target, prov, prov_path), "mode": mode, "note": a.note})
    note_in_archive(a.archive, vid, a.kind, target)
    print(f"registered {a.kind}: {target} ({mode}; sha256 {digest[:12]}…)")
    return 0


# ---------------------------------------------------------------- source search

def tokens(text):
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode().lower()
    stop = {"the", "a", "an", "of", "and", "in", "on", "to", "my", "de", "la", "el", "en", "y", "final", "export",
            "v1", "v2", "v3", "mp4", "mov", "edit", "video", "4k", "hd", "1080p", "720p"}
    return {w for w in re.split(r"[^a-z0-9]+", t) if len(w) > 1 and w not in stop}


def walk(dirs, max_files, exclude):
    seen = 0
    for d in dirs:
        d = Path(d).expanduser()
        if not d.is_dir():
            print(f"WARN  not a folder, skipped: {d}", file=sys.stderr)
            continue
        for dp, dn, fn in os.walk(d, followlinks=False):
            dn[:] = [x for x in dn if not x.startswith(".") and x not in SKIP_DIRS
                     and not any(C.inside(Path(dp) / x, e) for e in exclude)]
            here = Path(dp)
            if here.suffix.lower() in PROJECT_EXT:          # bundles such as .fcpbundle
                yield here, "project"
                dn[:] = []
                continue
            for f in fn:
                ext = Path(f).suffix.lower()
                if f.startswith("."):
                    continue
                kind = "video" if ext in VIDEO_EXT else "project" if ext in PROJECT_EXT else None
                if kind:
                    seen += 1
                    yield here / f, kind
                    if seen >= max_files:
                        print(f"WARN  stopped after {max_files} files (--max-files)", file=sys.stderr)
                        return


def file_date(p):
    st = p.stat()
    return getattr(st, "st_birthtime", None) or st.st_mtime


def metadata_score(path, kind, title_tokens, published_ts, yt_duration, dur=None):
    ev, score = [], 0.0
    nt = tokens(path.stem) | tokens(path.parent.name)
    overlap = len(nt & title_tokens) / max(1, len(title_tokens)) if title_tokens else 0
    if overlap:
        score += 0.4 * overlap
        ev.append(f"name shares {len(nt & title_tokens)} word(s) with the title")
    if published_ts:
        days = (published_ts - file_date(path)) / 86400
        if kind == "project" or (dur and yt_duration and abs(dur - yt_duration) <= max(2, 0.02 * yt_duration)):
            if -3 <= days <= 120:
                score += 0.3
                ev.append(f"dated {days:.0f} days before publication")
        elif 0 <= days <= 3 * 365:
            score += 0.2 * (1 - days / (3 * 365)) + 0.05
            ev.append(f"dated {days:.0f} days before publication")
        elif days < -3:
            score -= 0.1
    if dur and yt_duration:
        if abs(dur - yt_duration) <= max(2, 0.02 * yt_duration):
            score += 0.5
            ev.append(f"same duration as the published film ({dur:.1f} s)")
    return score, ev


def dhash_at(path, t):
    p = subprocess.run([C.need("ffmpeg"), "-nostdin", "-v", "error", "-ss", f"{max(0, t):.3f}", "-i", str(path),
                        "-frames:v", "1", "-vf", "scale=9:8:flags=area,format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    return _bits(p.stdout) if len(p.stdout) >= 72 else None


def _bits(b, off=0):
    bits = 0
    for r in range(8):
        for c in range(8):
            bits = (bits << 1) | (b[off + r * 9 + c] > b[off + r * 9 + c + 1])
    return bits


def dhash_series(path, step):
    """dHash of one frame every `step` seconds, in one decoding pass -> [(t, hash)]."""
    p = subprocess.run([C.need("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path), "-an",
                        "-vf", f"fps=1/{step:.4f}:round=near,scale=9:8:flags=area,format=gray", "-f", "rawvideo", "-"],
                       capture_output=True, stdin=subprocess.DEVNULL)
    b = p.stdout
    return [(i * step, _bits(b, i * 72)) for i in range(len(b) // 72)]


def hamming(a, b):
    return bin(a ^ b).count("1")


def envelope(path, rate=4, max_seconds=3600):
    """Log-RMS loudness envelope at `rate` values per second (mono, 8 kHz)."""
    p = subprocess.run([C.need("ffmpeg"), "-nostdin", "-v", "error", "-t", str(max_seconds), "-i", str(path), "-vn",
                        "-ac", "1", "-ar", "8000", "-f", "s16le", "-"], capture_output=True, stdin=subprocess.DEVNULL)
    pcm = array.array("h")
    pcm.frombytes(p.stdout[:len(p.stdout) // 2 * 2])
    n = 8000 // rate
    env = []
    for i in range(0, len(pcm) - n + 1, n):
        blk = pcm[i:i + n]
        env.append(10 * math.log10(sum(x * x for x in blk) / n + 1.0))
    return env


def decimate(env, k):
    return env if k <= 1 else [sum(env[i:i + k]) / len(env[i:i + k]) for i in range(0, len(env), k)]


def best_correlation(short, long, min_len=8):
    """Max Pearson correlation of `short` slid along `long` -> (r, offset_index)."""
    if len(short) < min_len or len(long) < len(short):
        return 0.0, None
    m = len(short)
    ms = sum(short) / m
    ds = [x - ms for x in short]
    ss = math.sqrt(sum(x * x for x in ds)) or 1e-9
    best, at = -1.0, None
    for off in range(0, len(long) - m + 1):
        w = long[off:off + m]
        mw = sum(w) / m
        dw = [x - mw for x in w]
        sw = math.sqrt(sum(x * x for x in dw)) or 1e-9
        r = sum(x * y for x, y in zip(ds, dw)) / (ss * sw)
        if r > best:
            best, at = r, off
    return best, at


def cmd_find_sources(a):
    vid = C.valid_video_id(a.video_id)
    root = C.project_root(a.project)
    folder, man, rec, _ = load_video(a.archive, vid)
    if rec is None:
        print(f"{vid} is not in the archive", file=sys.stderr)
        return 1
    C.need("ffprobe")
    title_tokens = tokens(rec.get("title") or "")
    pub = rec.get("published")
    pub_ts = time.mktime(time.strptime(pub, "%Y-%m-%d")) if pub else None
    ytd = rec.get("duration")
    ref = Path(a.reference) if a.reference else None
    if not ref:
        led = C.read_json(ledger_path(root, vid), {"sources": []})
        ref = next((Path(s["path"]) for s in reversed(led["sources"]) if s["kind"] in ("youtube", "proxy")
                    and Path(s["path"]).is_file()), None)
        proxy = folder / "proxies" / vid
        if not ref and proxy.is_dir():
            ref = next((p for p in proxy.iterdir() if p.suffix.lower() in VIDEO_EXT), None)
    exclude = [root / a.source_dir / "youtube", folder]
    cands = []
    for path, kind in walk(a.search, a.max_files, exclude):
        dur = None
        if kind == "video":
            try:
                if path.stat().st_size < 50_000:
                    continue
            except OSError:
                continue
        s, ev = metadata_score(path, kind, title_tokens, pub_ts, ytd)
        cands.append({"path": str(path), "type": kind, "score": s, "evidence": ev})
    # probe durations for the most promising videos (bounded), then re-score with duration
    vids = sorted([c for c in cands if c["type"] == "video"], key=lambda c: -c["score"])[:max(a.fingerprint_top * 5, 200)]
    for c in vids:
        j = ffprobe(c["path"])
        if not j:
            continue
        s = probe_summary(j)
        c["duration"] = s["duration"]
        c["score"], c["evidence"] = metadata_score(Path(c["path"]), "video", title_tokens, pub_ts, ytd, s["duration"])
    # fingerprints against the acquired copy
    fp_note = None
    if ref and ref.exists():
        ref_dur = probe_summary(ffprobe(ref) or {"streams": [], "format": {}})["duration"] or ytd or 0
        step = max(2.0, ref_dur / 240) if ref_dur else 5.0
        ref_hashes = dhash_series(ref, step)
        ref_env = envelope(ref)
        top = sorted([c for c in cands if c["type"] == "video" and c.get("duration")], key=lambda c: -c["score"])[:a.fingerprint_top]
        for c in top:
            p, d = Path(c["path"]), c["duration"]
            if ytd and abs(d - ytd) <= max(2, 0.02 * ytd):     # master candidate: same relative positions
                fr = [0.1 * k for k in range(1, 10)]
                dist = [hamming(h1, h2) for f in fr if (h1 := dhash_at(p, f * d)) is not None
                        and (h2 := dhash_at(ref, f * ref_dur)) is not None]
                if dist:
                    c["visual_distance"] = round(sum(dist) / len(dist), 1)
                    if c["visual_distance"] <= 10:
                        c["score"] += 0.8
                        c["evidence"].append(f"frames match the published film (mean dHash distance {c['visual_distance']})")
                r, off = best_correlation(envelope(p)[:len(ref_env)], ref_env) if ref_env else (0, None)
                if r and off is not None and r >= 0.85 and abs(off) <= 8:
                    c["score"] += 0.6
                    c["evidence"].append(f"soundtrack envelope matches (r {r:.2f})")
                c["role"] = "master"
            else:                                               # raw clip: does it appear in the film?
                hs = [h for f in (0.25, 0.5, 0.75) if (h := dhash_at(p, f * d)) is not None]
                best = min(((hamming(h, rh), t) for h in hs for t, rh in ref_hashes), default=(64, None))
                if best[0] <= 8:
                    c["score"] += 0.6
                    c["evidence"].append(f"a frame resembles the film near {best[1]:.0f} s (dHash distance {best[0]})")
                    c["appears_at"] = best[1]
                if d <= 600 and ref_env:
                    k = max(1, len(ref_env) // 2400)            # bound the search: at most ~2400 positions
                    r, off = best_correlation(decimate(envelope(p, max_seconds=600), k), decimate(ref_env, k))
                    if r >= 0.8:
                        c["score"] += 0.5
                        c["evidence"].append(f"its sound appears in the film near {off * k / 4:.0f} s (r {r:.2f})")
                        c.setdefault("appears_at", off * k / 4)
                c["role"] = "original-footage"
    else:
        fp_note = "no acquired or proxy copy to fingerprint against: metadata-only ranking (fetch a proxy first)"
    for c in cands:
        c.setdefault("role", "project" if c["type"] == "project" else
                     "master" if c.get("duration") and ytd and abs(c["duration"] - ytd) <= max(2, 0.02 * ytd) else "original-footage")
        c["confidence"] = "high" if c["score"] >= 1.2 else "medium" if c["score"] >= 0.6 else "low"
        c["score"] = round(c["score"], 3)
    cands = [c for c in cands if c["score"] > 0.15]
    cands.sort(key=lambda c: -c["score"])
    out = C.remaster_dir(root, vid)
    report = {"video_id": vid, "searched": [str(Path(d).expanduser()) for d in a.search], "generated": C.now(),
              "reference": str(ref) if ref else None, "note": fp_note, "candidates": cands[:500],
              "caution": "Candidates are evidence, not proof. Confirm before registering with `yt_acquire.py import`."}
    C.write_json(out / "source-candidates.json", report)
    lines = [f"# Source candidates for {vid}", "", f"Searched {len(a.search)} folder(s); reference: "
             f"{'acquired copy' if ref else 'none (metadata only)'}.", "",
             "| # | role | confidence | score | file | evidence |", "|---|---|---|---|---|---|"]
    for i, c in enumerate(cands[:50], 1):
        lines.append(f"| {i} | {c['role']} | {c['confidence']} | {c['score']} | `{Path(c['path']).name}` | {'; '.join(c['evidence'])} |")
    C.write_text(out / "source-candidates.md", "\n".join(lines) + "\n")
    by = {}
    for c in cands:
        if c["confidence"] != "low":
            by[c["role"]] = by.get(c["role"], 0) + 1
    print(f"{len(cands)} candidate(s); medium/high confidence: {by or 'none'}. Report: {out / 'source-candidates.md'}")
    if fp_note:
        print("NOTE ", fp_note)
    return 0


# ---------------------------------------------------------------- status and verify

def cmd_status(a):
    vid = C.valid_video_id(a.video_id)
    root = C.project_root(a.project)
    led = C.read_json(ledger_path(root, vid))
    if not led or not led["sources"]:
        print(f"no sources registered for {vid} yet: `fetch`, `import` or `find-sources`")
        return 0
    for s in led["sources"]:
        print(f"{s['priority']}  {s['kind']:9} {s.get('mode', 'acquired'):10} {s['path']}")
    best = led["sources"][0]
    print(f"best available source: {best['kind']} ({best['path']})")
    if best["kind"] == "youtube":
        print("NOTE  only a YouTube delivery copy: originals would give a better remaster (`find-sources`)")
    return 0


def cmd_verify(a):
    vid = C.valid_video_id(a.video_id)
    root = C.project_root(a.project)
    led = C.read_json(ledger_path(root, vid), {"sources": []})
    bad = 0
    for s in led["sources"]:
        p = Path(s["path"])
        if s.get("folder"):
            state = "present" if p.is_dir() else "MISSING"
        elif not p.exists():
            state = "MISSING"
        elif s.get("sha256") and C.sha256(p) != s["sha256"]:
            state = "MODIFIED"
        else:
            state = "intact"
        bad += state in ("MISSING", "MODIFIED")
        print(f"{state:9} {s['kind']:9} {p}")
    return 4 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("video_id"); f.add_argument("--project"); f.add_argument("--archive")
    f.add_argument("--quality", default="best", choices=["best", "compatible", "proxy"])
    f.add_argument("--max-height", type=int); f.add_argument("--hdr", action="store_true")
    f.add_argument("--captions", metavar="LANGS", help="caption languages for yt-dlp, e.g. 'en.*,es.*' or 'all'")
    f.add_argument("--thumbnail", action="store_true"); f.add_argument("--verify", default="quick", choices=["quick", "full", "none"])
    f.add_argument("--retries", type=int, default=3); f.add_argument("--dry-run", action="store_true")
    f.add_argument("--rights", choices=["owner", "licence", "permission"]); f.add_argument("--note")
    f.add_argument("--source-dir", default=C.SOURCE_DIR)
    i = sub.add_parser("import")
    i.add_argument("path"); i.add_argument("--video-id", required=True); i.add_argument("--project", required=True)
    i.add_argument("--kind", required=True, choices=["original", "project", "master", "takeout", "studio"])
    i.add_argument("--copy", action="store_true"); i.add_argument("--note"); i.add_argument("--archive")
    i.add_argument("--source-dir", default=C.SOURCE_DIR)
    s = sub.add_parser("find-sources")
    s.add_argument("video_id"); s.add_argument("--project", required=True); s.add_argument("--archive")
    s.add_argument("--search", nargs="+", required=True); s.add_argument("--reference")
    s.add_argument("--max-files", type=int, default=20000); s.add_argument("--fingerprint-top", type=int, default=40)
    s.add_argument("--source-dir", default=C.SOURCE_DIR)
    for name in ("status", "verify"):
        s = sub.add_parser(name)
        s.add_argument("video_id"); s.add_argument("--project", required=True)
    storage.add_override(f)
    storage.add_override(i)
    a = ap.parse_args(argv)
    if a.cmd in ("fetch", "import") and a.project and not getattr(a, "dry_run", False):
        storage.gate_or_exit(Path(a.project).expanduser(), "download" if a.cmd == "fetch" else "import",
                             override=a.storage_override)
    sd = getattr(a, "source_dir", None)
    if sd is not None and (Path(sd).is_absolute() or ".." in Path(sd).parts or len(Path(sd).parts) != 1):
        ap.error("--source-dir must be a single folder name inside the project, e.g. '00 - Source'")
    try:
        return {"fetch": cmd_fetch, "import": cmd_import, "find-sources": cmd_find_sources,
                "status": cmd_status, "verify": cmd_verify}[a.cmd](a)
    except C.InputError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
