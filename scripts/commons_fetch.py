#!/usr/bin/env python3
"""Licence-checked Wikimedia Commons fetch for study media. Standard library only.

EXPERIMENTAL. Added for the creative studies; render-validated only, not part of the stable skill surface.

  commons_fetch.py check TITLE [TITLE ...]                       licence verdict per file page (no download)
  commons_fetch.py adopt FIXTURE_DIR --path REL [--path REL ...] --dest DIR [--provenance FILE]     copy from a fixture set
  commons_fetch.py fetch TITLE [TITLE ...] --dest DIR [--role TEXT] [--width PX] [--max-mb N] [--dry-run]
                         [--provenance FILE] [--allow-over-limit] [--subfolder NAME]

TITLE is a Commons file name ("Hupisaaret Oulu 20260221.webm", with or without the File: prefix).

THE RULE. Only a file whose Commons file page states CC0 or public domain is downloaded. The licence is read from the
live page metadata (action=query, prop=imageinfo, extmetadata) at fetch time, never from memory, and a file that says
anything else (CC BY, CC BY-SA, a missing licence, an unreadable page) is refused with exit 2, so no half-licensed file
reaches a study. Every download is recorded in a PROVENANCE.json in the same shape as the benchmark fixture set: path,
bytes, sha256, role, origin, source_url, download_url, licence, licence_url, licence_page, author, plus fetch_date.
A re-fetch of a recorded path replaces its record.

What else is refused. A page that says attribution is required, or that lists usage restrictions (personality,
trademark and so on), is refused even when it says CC0 or public domain. Downloads go only to https hosts
commons.wikimedia.org, upload.wikimedia.org and thumb.wikimedia.org (where a scaled photograph is served), and every redirect is checked against the same list. An original
(video, audio, unscaled image) is verified against the sha1 Commons reports; a scaled photograph cannot be, and its
record says `sha1_verified: false`.

Why it is bounded. `--max-mb` (default 120) refuses a single file over the limit before downloading it (Commons reports
the size) and the download itself is cut off at the same cap while streaming, so a wrong size report cannot fill the disk.
`--allow-over-limit` lets one file past `--max-mb`, up to its reported size plus 1 MB; without it the cap is firm.
Requests are spaced (Commons answers 429 to bursts: the client waits and retries a few times). Photographs are
requested as a scaled original (`--width`, default 2400 px: Commons returns the original when it is not larger); video
and audio are the original file. Nothing is edited.

Where files land. Each fetch writes into a fresh subfolder of --dest (fetch-YYYYMMDD-HHMMSS, or --subfolder NAME if it
does not exist yet), under a sanitised local name (letters, digits, dot, dash, underscore). An existing file is never
overwritten, and two titles that sanitise to the same name are refused.

`adopt` copies files out of an existing fixture set (one with its own PROVENANCE.json) into a study's media folder,
never modifying the originals: each copy is checked against the fixture's recorded sha256 (a mismatch refuses), its
recorded licence must classify as CC0 or public domain (by the licence text or the licence URL), the path must stay inside
both the fixture set and the destination (no absolute paths, no `..`, no symlink out), and its record is carried over
with the path rewritten to the study's layout.

Exit codes: 0 ok, 1 network or download failure, 2 refused (licence, size, not found) or usage.
"""
import argparse
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "splice87-study-fetch/1.0 (licence-checked local media fetch)"
PAGE = "https://commons.wikimedia.org/wiki/File:"
CC0_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
PD_URL = "https://creativecommons.org/publicdomain/mark/1.0/"
IMAGE_MIME = ("image/jpeg", "image/png", "image/webp", "image/tiff")
ALLOWED_HOSTS = ("commons.wikimedia.org", "upload.wikimedia.org", "thumb.wikimedia.org")
OVER_LIMIT_SLACK = 1_000_000


class Refused(Exception):
    pass


_CC0_FORMS = re.compile(r"^(cc0( 1\.0( universal)?)?|cc[- ]zero)$")
_PD_FORMS = re.compile(r"^(public domain( mark( 1\.0)?)?|pdm( 1\.0)?|pd-[a-z0-9-]+)$")
_PD_KEY_FORMS = re.compile(r"^(pd|public domain|pdm|pd-[a-z0-9-]+)$")


def classify_licence(short, license_key=None):
    """-> ('cc0' | 'pd' | None, licence_url). Only these two are accepted, and only in their known forms (whole-string
    match, so "PD but CC-BY" or "CC0 except images" is not CC0 or public domain). When the file page gives a short name
    it decides alone: a short name that is not a known CC0 or public-domain form is refused whatever the licence key says
    (short "CC BY 4.0" with key "pd-x" is refused). The key is consulted only when there is no short name."""
    s = re.sub(r"\s+", " ", (short or "").strip().lower())
    key = (license_key or "").strip().lower()
    if s:
        if _CC0_FORMS.match(s):
            return "cc0", CC0_URL
        if _PD_FORMS.match(s):
            return "pd", PD_URL
        return None, None
    if key in ("cc0", "cc-zero"):
        return "cc0", CC0_URL
    if _PD_KEY_FORMS.match(key):
        return "pd", PD_URL
    return None, None


def strip_markup(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


def normalise_title(title):
    t = title.strip()
    if t.lower().startswith("file:"):
        t = t[5:]
    return t.replace("_", " ")


def check_url(url):
    """Only https on the two Wikimedia hosts. Raises Refused."""
    u = urllib.parse.urlsplit(url or "")
    if u.scheme != "https" or (u.hostname or "").lower() not in ALLOWED_HOSTS:
        raise Refused(f"{url!r} is not an https URL on {' or '.join(ALLOWED_HOSTS)}; refusing")
    return url


class _Redirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(urllib.parse.urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_Redirects)


def _open(url, retries=5, wait=20.0, sleep=1.5):
    check_url(url)
    for k in range(retries):
        time.sleep(sleep)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            r = _OPENER.open(req, timeout=120)
            check_url(r.geturl())
            return r
        except urllib.error.HTTPError as e:
            if e.code != 429 or k == retries - 1:
                raise
            time.sleep(wait * (k + 1))
    raise RuntimeError("unreachable")


def api(**params):
    params["format"] = "json"
    with _open(API + "?" + urllib.parse.urlencode(params)) as r:
        return json.load(r)


def file_info(title, call=api):
    """Live metadata for one file page: licence verdict, author, size, mime, original url. Raises Refused."""
    t = normalise_title(title)
    d = call(action="query", titles="File:" + t, prop="imageinfo",
             iiprop="size|mime|url|sha1|timestamp|extmetadata",
             iiextmetadatafilter="LicenseShortName|License|UsageTerms|Artist|Credit|DateTimeOriginal|ImageDescription|AttributionRequired|Restrictions")
    pages = (d.get("query") or {}).get("pages") or {}
    page = next(iter(pages.values()), {})
    if "missing" in page or not page.get("imageinfo"):
        raise Refused(f"{t}: no such file page on Commons")
    ii = page["imageinfo"][0]
    em = ii.get("extmetadata") or {}
    short = (em.get("LicenseShortName") or {}).get("value")
    key = (em.get("License") or {}).get("value")
    kind, lic_url = classify_licence(short, key)
    if kind is None:
        raise Refused(f"{t}: the file page says {short or 'no licence'!r}, not CC0 or public domain; refusing")
    attribution = strip_markup((em.get("AttributionRequired") or {}).get("value")).lower()
    if attribution == "true":
        raise Refused(f"{t}: the file page says attribution is required, which a CC0 or public-domain file does not need; refusing")
    restrictions = strip_markup((em.get("Restrictions") or {}).get("value"))
    if restrictions:
        raise Refused(f"{t}: the file page lists usage restrictions ({restrictions}); refusing")
    author = strip_markup((em.get("Artist") or {}).get("value")) or strip_markup((em.get("Credit") or {}).get("value"))
    return {"title": t, "licence": "CC0" if kind == "cc0" else (short or "Public domain"), "licence_class": kind,
            "licence_url": lic_url, "licence_page": PAGE + urllib.parse.quote(t.replace(" ", "_"), safe="(),'!~*:"),
            "author": author or "unknown (see the file page)", "bytes": ii.get("size"), "mime": ii.get("mime"),
            "original_url": check_url(ii.get("url")), "sha1": ii.get("sha1"), "width": ii.get("width"), "height": ii.get("height"),
            "taken": strip_markup((em.get("DateTimeOriginal") or {}).get("value")) or None,
            "description": strip_markup((em.get("ImageDescription") or {}).get("value"))[:200]}


def download_url(info, width):
    if info["mime"] in IMAGE_MIME and width:
        return ("https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(info["title"]) +
                f"?width={int(width)}")
    return info["original_url"]


def record_for(path, rel, info, url, role, when):
    data = Path(path).read_bytes()
    return {"path": rel, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "role": role,
            "origin": "fetched from Wikimedia Commons (licence read from the file page at fetch time; no local edits)",
            "generator_command": f"commons_fetch.py fetch '{info['title']}'" + (f" --width {info['width_requested']}" if info.get("width_requested") else ""),
            "source_url": info["licence_page"], "download_url": url, "licence": info["licence"],
            "licence_url": info["licence_url"], "licence_page": info["licence_page"], "author": info["author"],
            "fetch_date": when, "commons_sha1": info["sha1"], "sha1_verified": bool(info.get("sha1_verified"))}


def write_provenance(prov_path, records, extra=None):
    prov_path = Path(prov_path)
    doc = json.loads(prov_path.read_text()) if prov_path.is_file() else {"files": []}
    keep = [f for f in doc.get("files", []) if f.get("path") not in {r["path"] for r in records}]
    doc["files"] = sorted(keep + records, key=lambda f: f["path"])
    doc["total_bytes"] = sum(int(f.get("bytes") or 0) for f in doc["files"])
    doc.update(extra or {})
    prov_path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return doc


def safe_name(title):
    """A local file name from a Commons title: letters, digits, dot, dash, underscore only; no leading dot; bounded."""
    base = title.replace("\\", "/").rsplit("/", 1)[-1].replace(" ", "_")
    base = re.sub(r"[^A-Za-z0-9._-]", "", base).lstrip(".")
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    stem = re.sub(r"_+", "_", stem)[:100].strip("._-") or "file"
    ext = ext[:8]
    return f"{stem}.{ext}" if ext else stem


def _stream(response, target, cap):
    """Stream to `target` (exclusive create), cut off at `cap` bytes. -> (bytes, sha1 hex). A failure leaves nothing behind."""
    tmp = target.with_name(target.name + ".part")
    sha1, n = hashlib.sha1(), 0
    try:
        with open(tmp, "xb") as f:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                n += len(chunk)
                if n > cap:
                    raise Refused(f"{target.name}: the download passed the {cap / 1e6:.0f} MB cap; stopped and removed")
                sha1.update(chunk)
                f.write(chunk)
        if target.exists():
            raise Refused(f"{target.name} already exists; not overwriting")
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return n, sha1.hexdigest()


def fetch(titles, dest, role="", width=2400, max_mb=120.0, provenance=None, dry_run=False, call=api,
          opener=_open, now=None, allow_over_limit=False, subfolder=None):
    """Check every title first (one refusal stops everything, nothing downloaded), then download into a fresh
    subfolder of `dest`. -> records."""
    infos = [file_info(t, call) for t in titles]
    over = [i for i in infos if i["bytes"] and i["bytes"] > max_mb * 1e6 and i["mime"] not in IMAGE_MIME]
    if over and not allow_over_limit:
        i = over[0]
        raise Refused(f"{i['title']}: {i['bytes'] / 1e6:.0f} MB is over the {max_mb:g} MB limit (--max-mb; --allow-over-limit lifts it for this run)")
    names = [safe_name(i["title"]) for i in infos]
    if len(set(names)) != len(names):
        raise Refused("two titles map to the same local file name; fetch them separately")
    if dry_run:
        return [{"title": i["title"], "licence": i["licence"], "bytes": i["bytes"], "author": i["author"]} for i in infos]
    when = now or datetime.date.today().isoformat()
    dest = Path(dest)
    sub = subfolder or "fetch-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    if safe_name(sub) != sub or sub.startswith("."):
        raise Refused(f"subfolder {sub!r} is not a plain name")
    folder = dest / sub
    folder.parent.mkdir(parents=True, exist_ok=True)
    try:
        folder.mkdir()
    except FileExistsError:
        raise Refused(f"{folder} already exists; a fetch always writes into a fresh subfolder")
    records = []
    try:
        for info, name in zip(infos, names):
            scaled = info["mime"] in IMAGE_MIME and bool(width)
            info["width_requested"] = width if scaled else None
            url = check_url(download_url(info, width))
            cap = max_mb * 1e6
            if allow_over_limit and info["bytes"] and not scaled:
                cap = max(cap, info["bytes"] + OVER_LIMIT_SLACK)
            target = folder / name
            with opener(url) as r:
                n, sha1 = _stream(r, target, cap)
            if not scaled and info["sha1"] and sha1 != info["sha1"]:
                target.unlink(missing_ok=True)
                raise Refused(f"{info['title']}: sha1 {sha1} differs from the {info['sha1']} Commons reports; file removed")
            info["sha1_verified"] = bool(not scaled and info["sha1"])
            records.append(record_for(target, str(Path(dest.name) / sub / name), info, url, role or info["description"] or "fetched file", when))
    finally:
        if provenance and records:      # a later file failing never leaves earlier, kept files without their record
            write_provenance(provenance, records)
        try:
            folder.rmdir()              # a refused or failed fetch leaves no empty fetch folder (rmdir only removes an empty one)
        except OSError:
            pass
    return records


def _inside(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def row_licence_class(row):
    """'cc0' | 'pd' | None for a fixture row: the licence text first, then the licence URL."""
    kind = classify_licence(row.get("licence"), row.get("license_key"))[0]
    if kind:
        return kind
    return {CC0_URL: "cc0", PD_URL: "pd"}.get((row.get("licence_url") or "").strip())


def _copy_new(src, target):
    """Copy `src` to a path that does not exist (not even as a symlink): through a temp file created exclusively, then
    renamed, so a link planted at the target is never followed and an existing file is never overwritten."""
    target = Path(target)
    if os.path.lexists(target):
        raise Refused(f"{target} already exists (a file or a symlink); not overwriting")
    tmp = target.with_name(target.name + ".part")
    try:
        with open(src, "rb") as r, open(tmp, "xb") as w:
            shutil.copyfileobj(r, w)
        if os.path.lexists(target):
            raise Refused(f"{target} already exists (a file or a symlink); not overwriting")
        os.rename(tmp, target)       # rename replaces nothing here: the target did not exist a moment ago
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def adopt(fixture_dir, rels, dest, provenance=None):
    """Copy `rels` (paths inside the fixture set) into `dest`, verified against the fixture's PROVENANCE.json sha256,
    CC0 or public-domain only, and never outside the fixture set or the destination."""
    fixture_dir, dest = Path(fixture_dir), Path(dest)
    prov = fixture_dir / "PROVENANCE.json"
    try:
        rows = {f["path"]: f for f in json.loads(prov.read_text())["files"]}
    except (OSError, ValueError, KeyError):
        raise Refused(f"{prov} is missing or unreadable: not a fixture set")
    plan = []
    for rel in rels:
        if Path(rel).is_absolute() or ".." in Path(rel).parts or not Path(rel).parts:
            raise Refused(f"{rel}: must be a relative path inside the fixture set")
        row, src, target = rows.get(rel), fixture_dir / rel, dest / rel
        if not row or not src.is_file():
            raise Refused(f"{rel}: not in the fixture set's PROVENANCE.json (or the file is missing)")
        if not _inside(src, fixture_dir) or not _inside(target.parent, dest):
            raise Refused(f"{rel}: resolves outside the fixture set or the destination; refusing")
        if os.path.lexists(target):
            raise Refused(f"{rel}: {target} already exists (a file or a symlink); adopt never overwrites or follows a link")
        if row_licence_class(row) is None:
            raise Refused(f"{rel}: the fixture records {row.get('licence')!r}, not CC0 or public domain; refusing")
        if hashlib.sha256(src.read_bytes()).hexdigest() != row["sha256"]:
            raise Refused(f"{rel}: sha256 differs from the fixture's record; refusing to adopt a changed file")
        plan.append((rel, row, src, target))
    when = datetime.date.today().isoformat()
    records = []
    for rel, row, src, target in plan:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not _inside(target.parent, dest):
            raise Refused(f"{rel}: resolves outside the destination; refusing")
        _copy_new(src, target)
        records.append({**row, "path": str(Path(dest.name) / rel), "adopted_from": str(prov), "fetch_date": when})
    if provenance:
        write_provenance(provenance, records)
    return records


def main(argv=None):
    ap = argparse.ArgumentParser(description="EXPERIMENTAL. Licence-checked Wikimedia Commons fetch (CC0 / public domain only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="licence verdict, no download")
    c.add_argument("titles", nargs="+")
    f = sub.add_parser("fetch", help="check, download, record provenance")
    f.add_argument("titles", nargs="+")
    f.add_argument("--dest", required=True)
    f.add_argument("--role", default="")
    f.add_argument("--width", type=int, default=2400)
    f.add_argument("--max-mb", type=float, default=120.0)
    f.add_argument("--provenance", help="PROVENANCE.json to update (default: DEST/../PROVENANCE.json)")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--allow-over-limit", action="store_true", help="let a file past --max-mb (up to its reported size + 1 MB)")
    f.add_argument("--subfolder", help="name of the fresh subfolder under --dest (default: fetch-YYYYMMDD-HHMMSS)")
    ad = sub.add_parser("adopt", help="copy verified files from a fixture set")
    ad.add_argument("fixture")
    ad.add_argument("--path", action="append", required=True)
    ad.add_argument("--dest", required=True)
    ad.add_argument("--provenance")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "adopt":
            prov = a.provenance or str(Path(a.dest).resolve().parent / "PROVENANCE.json")
            for r in adopt(a.fixture, a.path, a.dest, prov):
                print(json.dumps({k: r[k] for k in ("path", "bytes", "sha256", "licence")}))
            return 0
        if a.cmd == "check":
            for t in a.titles:
                i = file_info(t)
                print(f"ok  {i['title']}  {i['licence']}  {i['author']}  {i['bytes']} bytes  {i['mime']}")
            return 0
        prov = a.provenance or str(Path(a.dest).resolve().parent / "PROVENANCE.json")
        recs = fetch(a.titles, a.dest, a.role, a.width, a.max_mb, prov, a.dry_run, allow_over_limit=a.allow_over_limit, subfolder=a.subfolder)
        for r in recs:
            print(json.dumps({k: r[k] for k in r if k in ("path", "title", "bytes", "sha256", "licence", "author")}))
        return 0
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    except (urllib.error.URLError, OSError) as e:
        print(f"commons_fetch: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
