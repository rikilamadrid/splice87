#!/usr/bin/env python3
"""Licence-checked Wikimedia Commons fetch for study media. Standard library only.

  commons_fetch.py check TITLE [TITLE ...]                       licence verdict per file page (no download)
  commons_fetch.py adopt FIXTURE_DIR --path REL [--path REL ...] --dest DIR [--provenance FILE]     copy from a fixture set
  commons_fetch.py fetch TITLE [TITLE ...] --dest DIR [--role TEXT] [--width PX] [--max-mb N] [--dry-run]
                         [--provenance FILE] [--allow-over-limit]

TITLE is a Commons file name ("Hupisaaret Oulu 20260221.webm", with or without the File: prefix).

THE RULE. Only a file whose Commons file page states CC0 or public domain is downloaded. The licence is read from the
live page metadata (action=query, prop=imageinfo, extmetadata) at fetch time, never from memory, and a file that says
anything else (CC BY, CC BY-SA, a missing licence, an unreadable page) is refused with exit 2, so no half-licensed file
reaches a study. Every download is recorded in a PROVENANCE.json in the same shape as the benchmark fixture set: path,
bytes, sha256, role, origin, source_url, download_url, licence, licence_url, licence_page, author, plus fetch_date.
A re-fetch of a recorded path replaces its record.

Why it is bounded. `--max-mb` (default 120) refuses a single file over the limit before downloading it (Commons reports
the size), and requests are spaced (Commons answers 429 to bursts: the client waits and retries a few times). Photographs
are requested as a scaled original (`--width`, default 2400 px: Commons returns the original when it is not larger);
video and audio are the original file. Nothing is edited.

`adopt` copies files out of an existing fixture set (one with its own PROVENANCE.json) into a study's media folder,
never modifying the originals: each copy is checked against the fixture's recorded sha256 (a mismatch refuses) and its
record is carried over with the path rewritten to the study's layout.

Exit codes: 0 ok, 1 network or download failure, 2 refused (licence, size, not found) or usage.
"""
import argparse
import datetime
import hashlib
import html
import json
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


class Refused(Exception):
    pass


def classify_licence(short, license_key=None):
    """-> ('cc0' | 'pd' | None, licence_url). Only these two are accepted; anything else returns None."""
    s = (short or "").strip().lower()
    key = (license_key or "").strip().lower()
    if s.startswith("cc0") or s.startswith("cc-zero") or key in ("cc0", "cc-zero"):
        return "cc0", CC0_URL
    if s.startswith("public domain") or s.startswith("pd") or key.startswith("pd") or key == "public domain":
        return "pd", PD_URL
    return None, None


def strip_markup(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


def normalise_title(title):
    t = title.strip()
    if t.lower().startswith("file:"):
        t = t[5:]
    return t.replace("_", " ")


def _open(url, retries=5, wait=20.0, sleep=1.5):
    for k in range(retries):
        time.sleep(sleep)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            return urllib.request.urlopen(req, timeout=120)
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
             iiextmetadatafilter="LicenseShortName|License|UsageTerms|Artist|Credit|DateTimeOriginal|ImageDescription")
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
    author = strip_markup((em.get("Artist") or {}).get("value")) or strip_markup((em.get("Credit") or {}).get("value"))
    return {"title": t, "licence": "CC0" if kind == "cc0" else (short or "Public domain"), "licence_class": kind,
            "licence_url": lic_url, "licence_page": PAGE + urllib.parse.quote(t.replace(" ", "_"), safe="(),'!~*:"),
            "author": author or "unknown (see the file page)", "bytes": ii.get("size"), "mime": ii.get("mime"),
            "original_url": ii.get("url"), "sha1": ii.get("sha1"), "width": ii.get("width"), "height": ii.get("height"),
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
            "fetch_date": when, "commons_sha1": info["sha1"]}


def write_provenance(prov_path, records, extra=None):
    prov_path = Path(prov_path)
    doc = json.loads(prov_path.read_text()) if prov_path.is_file() else {"files": []}
    keep = [f for f in doc.get("files", []) if f.get("path") not in {r["path"] for r in records}]
    doc["files"] = sorted(keep + records, key=lambda f: f["path"])
    doc["total_bytes"] = sum(int(f.get("bytes") or 0) for f in doc["files"])
    doc.update(extra or {})
    prov_path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    return doc


def fetch(titles, dest, role="", width=2400, max_mb=120.0, provenance=None, dry_run=False, call=api,
          opener=_open, now=None):
    """Check every title first (one refusal stops everything, nothing downloaded), then download. -> records."""
    infos = [file_info(t, call) for t in titles]
    for i in infos:
        if i["bytes"] and i["bytes"] > max_mb * 1e6 and i["mime"] not in IMAGE_MIME:
            raise Refused(f"{i['title']}: {i['bytes'] / 1e6:.0f} MB is over the {max_mb:g} MB limit (--max-mb)")
    if dry_run:
        return [{"title": i["title"], "licence": i["licence"], "bytes": i["bytes"], "author": i["author"]} for i in infos]
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    when = now or datetime.date.today().isoformat()
    records = []
    for info in infos:
        info["width_requested"] = width if info["mime"] in IMAGE_MIME else None
        url = download_url(info, width)
        name = info["title"].replace(" ", "_").replace(",", "")
        target = dest / name
        with opener(url) as r:
            tmp = target.with_suffix(target.suffix + ".part")
            with open(tmp, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            tmp.replace(target)
        records.append(record_for(target, str(Path(dest.name) / name), info, url, role or info["description"] or "fetched file", when))
    if provenance:
        write_provenance(provenance, records)
    return records


def adopt(fixture_dir, rels, dest, provenance=None):
    """Copy `rels` (paths inside the fixture set) into `dest`, verified against the fixture's PROVENANCE.json sha256."""
    fixture_dir, dest = Path(fixture_dir), Path(dest)
    prov = fixture_dir / "PROVENANCE.json"
    try:
        rows = {f["path"]: f for f in json.loads(prov.read_text())["files"]}
    except (OSError, ValueError, KeyError):
        raise Refused(f"{prov} is missing or unreadable: not a fixture set")
    records = []
    for rel in rels:
        row, src = rows.get(rel), fixture_dir / rel
        if not row or not src.is_file():
            raise Refused(f"{rel}: not in the fixture set's PROVENANCE.json (or the file is missing)")
        if hashlib.sha256(src.read_bytes()).hexdigest() != row["sha256"]:
            raise Refused(f"{rel}: sha256 differs from the fixture's record; refusing to adopt a changed file")
    when = datetime.date.today().isoformat()
    for rel in rels:
        row, src = rows[rel], fixture_dir / rel
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        records.append({**row, "path": str(Path(dest.name) / rel), "adopted_from": str(prov), "fetch_date": when})
    if provenance:
        write_provenance(provenance, records)
    return records


def main(argv=None):
    ap = argparse.ArgumentParser(description="Licence-checked Wikimedia Commons fetch (CC0 / public domain only).")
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
        recs = fetch(a.titles, a.dest, a.role, a.width, a.max_mb, prov, a.dry_run)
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
