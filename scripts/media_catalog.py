#!/usr/bin/env python3
"""Persistent media catalogue with pluggable, read-only media sources (SPLICE87). The incremental layer:
stable ids and change detection make every later step (triage, fetch, probe, transcription, deep review) redo
only what is new or changed.

Standard library only. Optional tools are detected when a command needs them:
  photos  Apple Photos through the shared PhotoKit helper (photos_lib.py / photos_kit.swift: macOS with swiftc)
          and, when installed, osxphotos for people, albums, keywords, places and Photos' search labels
          (`uv tool install osxphotos`, MIT; FILM_EDITOR_OSXPHOTOS may point at it)
  fs      a folder of media files (no extra tools)
  ffprobe for `probe`, ffmpeg for `posters`

The catalogue is one private SQLite file, by convention <project>/.film-editor/catalog/catalog.sqlite (never in
the skill repository, never inside a .photoslibrary package). Each asset has a stable id that survives renames:
  photos:<library hash>:<Photos uuid>      fs:<sha1 of the absolute path>
A source fingerprint (the PhotoKit resources, or osxphotos' fingerprint and adjustments, or size:mtime for files)
detects edits; a changed asset is marked `changed` and its analysis states go back to pending. Rediscovery is
idempotent.

Commands
  init      CATALOG
  discover  CATALOG --source photos [--via auto|index|osxphotos] [--from DATE] [--to DATE] [--videos-only]
                    [--library PATH] [--refresh]
            CATALOG --source fs --dir DIR    (a still's own EXIF capture time and GPS go to meta.exif and lat/lon;
                                              `created` stays the file time and is not a capture time)
            auto (default): the PhotoKit index (no download, no osxphotos) enriched by osxphotos when installed
  fetch     CATALOG --dest DIR [--ids-file F] [--limit N] [--kind video|photo] [--floor-gb N] [--dry-run]
            [--timeout S] [--recheck] [--storage-override]
            materialise Photos originals as read-only managed copies through `photos_kit export` (downloads
            iCloud-only originals). Up-front estimate and storage gate, a free-space floor re-checked before every
            file, progress (n/N, bytes, ETA), resumable (an existing managed copy is adopted only when its SHA-256
            matches the recorded one or a fresh stream of the original from Photos; otherwise it is a 'conflict'
            and both are left as they are; never
            downloaded twice). An iCloud or network failure is recorded as fetch_state='error' and retried by the
            next run; nothing is ever marked missing. Never hardlinks into the library package.
            Exit 0 done; 1 done with errors; 2 storage refused or changed; 3 no Photos access; 4 stopped at the floor.
  probe     CATALOG               ffprobe every materialised video not yet probed
  posters   CATALOG --dest DIR    poster frames for assets without a source preview (fs source)
  privacy   CATALOG [--hold-albums A,B] [--hold-words w1,w2] [--hold ID,...] [--release ID,...] [--reason TEXT]
            mark assets never to be viewed by a cloud model. A rule pass (albums/words, plus anything
            hidden in Photos) recomputes rule holds from the lists given, so pass the full lists each time;
            --hold/--release alone change manual holds only, and a release outlasts later rule passes
  evidence  CATALOG --project ROOT   copy photos_verify.py evidence (photos-verified, file unchanged) into
            assets.photos_evidence for catalogued files inside the project
  dupes     CATALOG               duplicate groups: same managed-copy hash, or same name and size across sources
  status    CATALOG               coverage of every processing stage
  decode    CATALOG               decode one local picture frame per available asset without writing media
  sound     CATALOG --asset ID --sha256 HASH --events FILE    record local acoustic classifier candidates
  query     CATALOG SQL           read-only convenience

Nothing here writes to a Photos library or a source folder. osxphotos is only run with `query`.
See references/media-sources.md.
"""
import argparse, datetime as dt, hashlib, json, math, os, re, shutil, sqlite3, stat, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import photos_lib as PL  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets(
  id TEXT PRIMARY KEY, source TEXT, source_ref TEXT, library TEXT,
  kind TEXT, created TEXT, tz TEXT, original_filename TEXT, uti TEXT,
  filesize INTEGER, width INTEGER, height INTEGER, src_fingerprint TEXT,
  date_modified TEXT, has_adjustments INTEGER, favorite INTEGER, hidden INTEGER,
  screen_recording INTEGER, slow_mo INTEGER, time_lapse INTEGER,
  persons TEXT, albums TEXT, labels TEXT, ai_caption TEXT, place TEXT,
  lat REAL, lon REAL, in_cloud_only INTEGER, source_path TEXT,
  first_seen TEXT, last_seen TEXT, changed INTEGER DEFAULT 0,
  privacy TEXT DEFAULT 'ok', privacy_reason TEXT,
  local_path TEXT, local_sha TEXT, fetch_state TEXT DEFAULT 'pending', fetch_error TEXT,
  duration REAL, disp_w INTEGER, disp_h INTEGER, orientation TEXT, fps TEXT, codec TEXT,
  pix_fmt TEXT, color_transfer TEXT, color_primaries TEXT, hdr TEXT, audio INTEGER,
  probe_state TEXT DEFAULT 'pending',
  tech_state TEXT DEFAULT 'pending', transcribe_state TEXT DEFAULT 'pending',
  visual_state TEXT DEFAULT 'pending', select_tier TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS segments(            -- timestamped dialogue / sound events
  asset_id TEXT, t0 REAL, t1 REAL, kind TEXT, lang TEXT, text TEXT, conf REAL, src TEXT);
CREATE TABLE IF NOT EXISTS visual(              -- cached visual notes, one row per look
  asset_id TEXT, t0 REAL, t1 REAL, note TEXT, people TEXT, tags TEXT, scores TEXT,
  reviewer TEXT, sheet TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS moments(             -- editorial selects at scene level
  id INTEGER PRIMARY KEY AUTOINCREMENT, asset_id TEXT, t_in REAL, t_out REAL,
  tier TEXT, categories TEXT, title TEXT, why TEXT, dialogue TEXT, scores TEXT,
  created TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS usage(asset_id TEXT, sequence TEXT, version TEXT, t_in REAL, t_out REAL, rec_in REAL);
CREATE TABLE IF NOT EXISTS runs(at TEXT, cmd TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS seg_asset ON segments(asset_id);
CREATE INDEX IF NOT EXISTS vis_asset ON visual(asset_id);
CREATE INDEX IF NOT EXISTS mom_asset ON moments(asset_id);
"""
# Columns other tools add on demand (triage_sheets: code; boundaries: window/role columns).
EXTRA_COLS = (("meta", "TEXT"), ("poster", "TEXT"), ("triage", "TEXT"), ("priority", "REAL"), ("code", "TEXT"),
              ("in_window", "INTEGER"), ("excluded", "TEXT"), ("subject_role", "TEXT"), ("role_basis", "TEXT"),
              ("photos_id", "TEXT"), ("resource_size", "INTEGER"), ("photos_evidence", "TEXT"),
              ("decode_state", "TEXT DEFAULT 'pending'"), ("decode_stamp", "TEXT"), ("decode_error", "TEXT"))
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mts"}
MEDIA_EXT = VIDEO_EXT | {".heic", ".jpg", ".jpeg", ".png", ".dng"}


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def ensure_columns(con, cols=EXTRA_COLS):
    have = {r[1] for r in con.execute("PRAGMA table_info(assets)")}
    for c, t in cols:
        if c not in have:
            con.execute(f"ALTER TABLE assets ADD COLUMN {c} {t}")


def private_out(path):
    """A private output path (catalogue, posters, sheets, transcripts, managed copies): never inside a Photos library
    package, never inside the skill repository (keep them under <project>/.film-editor/ or the data home)."""
    p = PL.refuse_photos_library(path)
    if p == SKILL_ROOT or SKILL_ROOT in p.parents:
        sys.exit(f"REFUSING: {p} is inside the skill repository; keep catalogues, sheets and transcripts under "
                 "<project>/.film-editor/ or the data home (they are private)")
    return p


def default_dir(catalog, name):
    """<.film-editor>/<name> next to a catalogue at <project>/.film-editor/catalog/catalog.sqlite."""
    c = Path(catalog).resolve()
    base = c.parent.parent if c.parent.name == "catalog" else c.parent
    return base / name


def db(path):
    path = private_out(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    ensure_columns(con)
    os.chmod(path, 0o600)
    return con


def log_run(con, cmd, detail):
    con.execute("INSERT INTO runs VALUES(?,?,?)", (now(), cmd, json.dumps(detail)))
    con.commit()


def need(tool, hint):
    p = shutil.which(tool)
    if not p:
        sys.exit(f"missing dependency: {tool} not found on PATH. {hint}")
    return p


OSXPHOTOS_HINT = ("osxphotos is optional and macOS only: `uv tool install osxphotos` (MIT), "
                  "after the director agrees to the installation. See references/media-sources.md.")


def gb(n):
    return f"{(n or 0) / 1e9:.2f} GB"


def eta(done_bytes, total_bytes, started):
    el = time.time() - started
    if done_bytes <= 0 or el <= 0:
        return "?"
    s = (total_bytes - done_bytes) / (done_bytes / el)
    return f"{int(s // 3600)}h{int(s % 3600 // 60):02d}m" if s >= 3600 else f"{int(s // 60)}m{int(s % 60):02d}s"


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# ---------------------------------------------------------------- sources
def photos_meta(x):
    ex = x.get("exif_info") or {}; si = x.get("search_info") or {}; sc = x.get("score") or {}
    keep = ("activities", "human_actions", "sounds", "age_groups", "labels", "venue_types", "holidays",
            "events", "event_types", "pets", "times_of_day", "season", "city", "country", "place_names")
    return dict(duration=ex.get("duration"), fps=ex.get("fps"), codec=ex.get("codec"), camera=ex.get("camera_model"),
                search={k: si.get(k) for k in keep if si.get(k)},
                scores={k: round(v, 3) for k, v in sc.items() if isinstance(v, (int, float))})


def photos_poster(x):
    ds = [p for p in (x.get("path_derivatives") or []) if os.path.exists(p)]
    return max(ds, key=os.path.getsize) if ds else None   # largest local preview JPEG (read in place, never copied)


def bound(text, name):
    if not text:
        return None
    try:
        b = dt.datetime.fromisoformat(text)
    except ValueError:
        sys.exit(f"{name} must be ISO 8601, e.g. 2031-03-01 or 2031-03-01T09:00:00+01:00")
    return b if b.tzinfo else b.astimezone()          # a naive bound is this Mac's local time


def index_records(a, libhash):
    """{uuid: record} from the shared PhotoKit index (photos_lib): no network, no osxphotos."""
    exe = PL.photokit_bin(a.photokit)
    try:
        doc, _ = PL.get_index(exe, a.refresh, a.max_age_hours, log)
    except PL.NoAccess as e:
        sys.exit(f"STOPPED: {e}")
    lo, hi = bound(a.from_date, "--from"), bound(a.to_date, "--to")
    out = {}
    for uuid, rows in PL.by_asset(doc["resources"]).items():
        p = PL.primary_resource(rows)
        if p is None or (a.videos_only and p.get("media") != PL.MEDIA_VIDEO):
            continue
        when = dt.datetime.fromtimestamp(p["date"]).astimezone() if isinstance(p.get("date"), (int, float)) else None
        if (lo and (when is None or when < lo)) or (hi and (when is None or when >= hi)):
            continue
        sig = sorted((str(r.get("type")), r["name"], r.get("size") or 0) for r in rows)
        out[uuid] = dict(id=f"photos:{libhash}:{uuid}", source="photos", source_ref=uuid,
                         kind="video" if p.get("media") == PL.MEDIA_VIDEO else "photo",
                         created=when.isoformat(timespec="seconds") if when else None,
                         original_filename=p["name"], filesize=p.get("size"),
                         src_fingerprint="pk:" + hashlib.sha1(json.dumps(sig).encode()).hexdigest()[:16],
                         in_cloud_only=None if p.get("local") is None else int(not p["local"]),
                         photos_id=p["id"], resource_size=p.get("size"),
                         meta=dict(duration=p.get("dur") or None, resources=len(rows)))
    return out, doc


def osxphotos_rows(a, exe, lib, required):
    import photos_import as PI
    cmd = [exe, "query", "--library", str(lib), "--json"]
    if a.from_date: cmd += ["--from-date", a.from_date]
    if a.to_date: cmd += ["--to-date", a.to_date]
    if a.videos_only: cmd += ["--only-movies"]
    out = subprocess.run(cmd, capture_output=True, text=True)
    msg = ("osxphotos query failed (Photos access? the terminal app needs Full Disk Access in System Settings > "
           "Privacy & Security; ask the director to grant it):\n" + (out.stderr or "")[-800:])
    if out.returncode:
        if required:
            sys.exit(msg)
        log("warning: " + msg + "\ncontinuing with the PhotoKit index only (no people, albums or keywords)")
        return []
    try:
        return PI.json_list(out.stdout or "[]")
    except ValueError as e:
        if required:
            sys.exit(f"osxphotos query: {e}")
        log(f"warning: osxphotos query: {e}; continuing with the PhotoKit index only")
        return []


def osxphotos_record(x, libhash):
    uuid = x["uuid"]
    return dict(id=f"photos:{libhash}:{uuid}", source="photos", source_ref=uuid,
                kind="video" if x.get("ismovie") else "photo", created=x.get("date"),
                tz=x.get("tzname"), original_filename=x.get("original_filename"),
                uti=x.get("uti_original") or x.get("uti"), filesize=x.get("original_filesize"),
                width=x.get("original_width") or x.get("width"),
                height=x.get("original_height") or x.get("height"),
                src_fingerprint="ox:" + (x.get("fingerprint") or ""),
                date_modified=x.get("date_modified") or "", has_adjustments=int(bool(x.get("hasadjustments"))),
                favorite=int(bool(x.get("favorite"))), hidden=int(bool(x.get("hidden"))),
                screen_recording=int(bool(x.get("screen_recording"))),
                slow_mo=int(bool(x.get("slow_mo"))), time_lapse=int(bool(x.get("time_lapse"))),
                persons=json.dumps([p for p in x.get("persons", []) if p != "_UNKNOWN_"], ensure_ascii=False),
                albums=json.dumps(x.get("albums", []), ensure_ascii=False),
                labels=json.dumps((x.get("labels") or [])[:20] + [k for k in (x.get("keywords") or [])
                                                                  if k not in (x.get("labels") or [])][:20],
                                  ensure_ascii=False),
                ai_caption=x.get("ai_caption"),
                place=json.dumps((x.get("place") or {}).get("name"), ensure_ascii=False),
                lat=x.get("latitude"), lon=x.get("longitude"),
                in_cloud_only=int(bool(x.get("ismissing"))), source_path=x.get("path"),
                meta=photos_meta(x), poster=photos_poster(x))


ENRICH_KEEP_FROM_INDEX = ("photos_id", "resource_size", "src_fingerprint", "original_filename", "filesize",
                          "in_cloud_only", "kind")


def discover_photos(con, a):
    import photos_import as PI
    lib = Path(a.library).expanduser() if a.library else PL.library_path()
    libhash = PL.library_hash(lib)
    ox = PI.find_osxphotos()
    use_pk = a.via in ("auto", "index") and (a.via == "index" or PL.photokit_available(a.photokit))
    use_ox = a.via == "osxphotos" or (a.via == "auto" and bool(ox))
    if a.via == "osxphotos" and not ox:
        sys.exit("missing dependency: osxphotos not found on PATH. " + OSXPHOTOS_HINT)
    if not (use_pk or use_ox):
        sys.exit("missing dependency: Apple Photos discovery needs the PhotoKit helper (macOS with swiftc: "
                 "`xcode-select --install`) or osxphotos. " + OSXPHOTOS_HINT)
    recs, via = {}, []
    if use_pk:
        recs, _ = index_records(a, libhash)
        via.append("photokit-index")
    if use_ox:
        rows = osxphotos_rows(a, ox, lib, required=not use_pk)
        if rows:
            via.append("osxphotos")
        for x in rows:
            e = osxphotos_record(x, libhash)
            base = recs.get(x["uuid"])
            if base:                                   # the index stays the source of ids, sizes and fingerprints
                meta = {**e["meta"], **{k: v for k, v in base["meta"].items() if v is not None}}
                base.update({k: v for k, v in e.items() if k not in ENRICH_KEEP_FROM_INDEX and v is not None})
                base["meta"] = meta
            elif not use_pk:
                e.update(photos_id=f"{x['uuid']}/L0/001", resource_size=e["filesize"])
                recs[x["uuid"]] = e
    new = changed = seen = 0; t = now()
    for rec in recs.values():
        rec["library"] = str(lib)
        aid = rec["id"]
        old = con.execute("SELECT src_fingerprint, has_adjustments, meta FROM assets WHERE id=?", (aid,)).fetchone()
        meta = rec.pop("meta")
        if old is None:
            rec.update(first_seen=t, last_seen=t, meta=json.dumps(meta, ensure_ascii=False))
            con.execute(f"INSERT INTO assets({','.join(rec)}) VALUES({','.join('?' * len(rec))})", list(rec.values()))
            new += 1
            continue
        seen += 1
        ofp, nfp = old[0] or "", rec.get("src_fingerprint") or ""
        ch = int(ofp[:3] == nfp[:3] and ofp != nfp)    # compare like with like (index vs osxphotos fingerprints)
        if "has_adjustments" in rec and old[1] is not None and nfp.startswith("ox:"):
            ch = ch or int(int(old[1]) != rec["has_adjustments"])
        merged = {**json.loads(old[2] or "{}"), **{k: v for k, v in meta.items() if v is not None}}
        rec.update(last_seen=t, meta=json.dumps(merged, ensure_ascii=False))
        sets = ",".join(f"{k}=?" for k in rec if k != "id")
        con.execute(f"UPDATE assets SET {sets}, changed=changed OR ? WHERE id=?",
                    [v for k, v in rec.items() if k != "id"] + [ch, aid])
        if ch:
            changed += 1
            con.execute("UPDATE assets SET fetch_state='pending', probe_state='pending', tech_state='pending', "
                        "transcribe_state='pending', visual_state='pending', decode_state='pending', "
                        "decode_stamp=NULL, decode_error=NULL WHERE id=?", (aid,))
            con.execute("DELETE FROM segments WHERE asset_id=? AND kind='sound'", (aid,))
    con.commit()
    res = dict(source="photos", via="+".join(via), library=str(lib), returned=len(recs), new=new, already=seen,
               changed=changed)
    log_run(con, "discover", res); print(json.dumps(res))


def still_exif(path):
    """{captured_at, lat, lon, orientation} from a still's own EXIF (read in pure Python by photo_ingest); {} when it
    carries none, None when it cannot be read. Nothing is inferred: the file's modification time is not a capture."""
    import photo_ingest as PI
    try:
        with open(path, "rb") as f:
            head = f.read(512 * 1024)
    except OSError:
        return None
    ex = PI.read_exif(head)
    out = {}
    if (when := PI.capture(ex)):
        out["captured_at"] = when
    if isinstance(ex.get("gps"), dict):
        out["lat"], out["lon"] = ex["gps"]["lat"], ex["gps"]["lon"]
    if ex.get("orientation"):
        out["orientation"] = ex["orientation"]
    return out


def record_exif(con, aid, path):
    """Store a still's EXIF in meta.exif (and its GPS in lat/lon), so later steps read the catalogue, not the file."""
    got = still_exif(path)
    if got is None:
        return
    con.execute("UPDATE assets SET meta=json_set(coalesce(meta,'{}'),'$.exif',json(?)), lat=?, lon=? WHERE id=?",
                (json.dumps(got), got.get("lat"), got.get("lon"), aid))


def discover_fs(con, a):
    if not a.dir:
        sys.exit("discover --source fs needs --dir DIR")
    root = Path(a.dir).resolve()
    if not root.is_dir():
        sys.exit(f"not a folder: {root}")
    new = seen = changed = 0; t = now()
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if p.suffix.lower() not in MEDIA_EXT or any(part.startswith(".") for part in rel.parts) or not p.is_file():
            continue
        st = p.stat(); aid = "fs:" + hashlib.sha1(str(p).encode()).hexdigest()[:16]
        old_format = f"{st.st_size}:{int(st.st_mtime)}"
        fp = decode_stamp(st)
        kind = "video" if p.suffix.lower() in VIDEO_EXT else "photo"
        old = con.execute("SELECT src_fingerprint FROM assets WHERE id=?", (aid,)).fetchone()
        if old is None:
            con.execute("INSERT INTO assets(id,source,source_ref,kind,original_filename,filesize,src_fingerprint,"
                        "created,source_path,local_path,fetch_state,first_seen,last_seen,in_cloud_only) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0)",
                        (aid, "fs", str(p), kind, p.name, st.st_size, fp,
                         dt.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(), str(p), str(p), "done", t, t))
            new += 1
            if kind == "photo":
                record_exif(con, aid, p)
        else:
            seen += 1
            if old[0] == old_format:
                con.execute("UPDATE assets SET src_fingerprint=? WHERE id=?", (fp, aid))
            elif old[0] != fp:
                changed += 1
                con.execute("UPDATE assets SET src_fingerprint=?, filesize=?, changed=1, probe_state='pending', "
                            "tech_state='pending', transcribe_state='pending', visual_state='pending', "
                            "decode_state='pending', decode_stamp=NULL, decode_error=NULL WHERE id=?",
                            (fp, st.st_size, aid))
                con.execute("DELETE FROM segments WHERE asset_id=? AND kind='sound'", (aid,))
                if kind == "photo":
                    record_exif(con, aid, p)
            if kind == "photo" and con.execute("SELECT json_type(coalesce(meta,'{}'),'$.exif') IS NULL FROM assets "
                                                 "WHERE id=?", (aid,)).fetchone()[0]:
                record_exif(con, aid, p)                  # catalogued before stills carried their EXIF
            con.execute("UPDATE assets SET last_seen=? WHERE id=?", (t, aid))
    con.commit()
    res = dict(source="fs", dir=str(root), new=new, already=seen, changed=changed)
    log_run(con, "discover", res); print(json.dumps(res))


# ---------------------------------------------------------------- fetch (materialise)
def quick_sha(path, chunk=4 << 20):
    h = hashlib.sha256(); size = os.path.getsize(path); h.update(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(chunk))
        if size > chunk:
            f.seek(max(0, size - chunk)); h.update(f.read(chunk))
    return h.hexdigest()[:24]


def stem_for(created, uuid):
    stamp = (created or "")[:19].replace("-", "").replace(":", "").replace("T", "_")
    return f"{stamp}_{uuid[:8]}"


def floor_bytes(a):
    import storage as S
    if a.floor_gb is not None:
        return int(a.floor_gb * 1e9)
    try:
        return int(float(S.load_policy()["tiers_gb"]["warning"]) * S.GB)
    except SystemExit:
        return int(60 * 1e9)


def free_bytes(path):
    p = Path(path)
    while not p.exists():
        p = p.parent
    st = os.statvfs(p)
    return st.f_bavail * st.f_frsize


def recheck_done(con, verify_sha):
    """Managed copies recorded as fetched but gone or changed go back to pending (fetched again next)."""
    n = 0
    for aid, path, sha, size in con.execute("SELECT id, local_path, local_sha, coalesce(resource_size, filesize) "
                                            "FROM assets WHERE source='photos' AND fetch_state='done'").fetchall():
        ok = bool(path) and os.path.isfile(path) and (not size or os.path.getsize(path) == size)
        if ok and verify_sha and sha:
            ok = PL.sha256_file(path) == sha if len(sha) == 64 else quick_sha(path) == sha
        if not ok:
            n += 1
            con.execute("UPDATE assets SET fetch_state='pending', fetch_error=? WHERE id=?",
                        ("managed copy missing or changed; fetched again", aid))
    con.commit()
    return n


class FetchCopyChanged(Exception):
    """The batch must stop before recording an unverified destination or file."""


def directory_matches(path, identity):
    try:
        return os.path.samestat(identity, path.stat())
    except OSError:
        return False


def file_identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def check_fetch_copy(path, directory, identity):
    if not directory_matches(path.parent, directory):
        raise FetchCopyChanged("the import destination disappeared or changed")
    try:
        live = path.stat(follow_symlinks=False)
    except OSError as error:
        raise FetchCopyChanged(f"{path.name} could not be rechecked") from error
    if file_identity(live) != file_identity(identity):
        raise FetchCopyChanged(f"{path.name} changed while it was being verified")


def hash_fetch_copy(path, directory, size, read_only_sha=None):
    """Hash a pinned file and verify that the catalogue path still names those bytes."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size != size or before.st_dev != directory.st_dev:
                raise FetchCopyChanged(f"{path.name} is no longer the expected regular file")
            check_fetch_copy(path, directory, before)
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            check_fetch_copy(path, directory, before)
            if digest == read_only_sha:
                os.fchmod(stream.fileno(), 0o444)
                after = os.fstat(stream.fileno())
                # chmod may advance ctime, but the bytes and file identity must stay unchanged.
                if file_identity(after)[:-1] != file_identity(before)[:-1]:
                    raise FetchCopyChanged(f"{path.name} changed while it was being protected")
                check_fetch_copy(path, directory, after)
                before = after
            return digest, before
    except OSError as error:
        raise FetchCopyChanged(f"{path.name} could not be verified on the working volume") from error


def fetch(con, a):
    import storage as S
    dest = private_out(a.dest)
    reset = recheck_done(con, a.recheck)
    rows = con.execute("SELECT id, source_ref, created, kind, original_filename, photos_id, "
                       "coalesce(resource_size, filesize) FROM assets WHERE source='photos' AND fetch_state!='done' "
                       "AND coalesce(hidden,0)=0 ORDER BY created, id").fetchall()
    if a.ids_file:
        want = set(Path(a.ids_file).read_text().split())
        codes = dict(con.execute("SELECT id, code FROM assets"))
        rows = [r for r in rows if r[0] in want or r[1] in want or codes.get(r[0]) in want]
    if a.kind:
        rows = [r for r in rows if r[3] == a.kind]
    if a.limit:
        rows = rows[: a.limit]
    plan, adopted, unknown, conflicts = [], 0, 0, 0
    verified_copies = []
    shas = dict(con.execute("SELECT id, local_sha FROM assets WHERE local_sha IS NOT NULL"))
    for aid, uuid, created, kind, name, pid, size in rows:
        final = stem_for(created, uuid) + Path(name or "").suffix.lower()
        if not size:
            unknown += 1
            con.execute("UPDATE assets SET fetch_state='error', fetch_error=? WHERE id=?",
                        ("original size unknown: run `discover --source photos` with the PhotoKit index", aid))
            continue
        target = dest / final
        x = dict(id=aid, uuid=uuid, photos_id=pid or f"{uuid}/L0/001", size=size, name=final, check=False)
        if os.path.lexists(target):
            if not target.is_file() or target.is_symlink() or target.stat().st_size != size:
                conflicts += 1
                con.execute("UPDATE assets SET fetch_state='conflict', fetch_error=? WHERE id=?",
                            (f"conflict: {target.name} exists and is not this original (other size or not a file); "
                             "both left as they are: move or rename it, then fetch again", aid))
                continue
            rec = shas.get(aid)
            if rec and len(rec) == 64:                           # a recorded SHA-256 decides without Photos
                try:
                    directory = dest.stat()
                    digest, identity = hash_fetch_copy(target, directory, size)
                except (OSError, FetchCopyChanged) as error:
                    con.rollback()
                    log(f"STOPPED: {error}. Reconnect the working volume and rerun fetch.")
                    return 2
                if digest == rec:                               # resumed: the bytes this catalogue recorded
                    con.execute("UPDATE assets SET fetch_state='done', local_path=?, fetch_error=NULL, changed=0 "
                                "WHERE id=?", (str(target), aid))
                    verified_copies.append((target, directory, identity))
                    adopted += 1
                else:
                    conflicts += 1
                    con.execute("UPDATE assets SET fetch_state='conflict', fetch_error=? WHERE id=?",
                                (f"conflict: {target.name} differs from the SHA-256 recorded when it was fetched; "
                                 "both left as they are: move or rename it, then fetch again", aid))
                continue
            x["check"] = True                                    # same size, no trusted hash: compare with Photos
        plan.append(x)
    try:
        for copy in verified_copies:
            check_fetch_copy(*copy)
    except FetchCopyChanged as error:
        con.rollback()
        log(f"STOPPED: {error}. Reconnect the working volume and rerun fetch.")
        return 2
    con.commit()
    total = sum(x["size"] for x in plan)
    floor = floor_bytes(a)
    free = free_bytes(dest)
    est = dict(to_fetch=len(plan), estimated_gb=round(total / 1e9, 2), already_present=adopted, reset=reset,
               to_verify_by_hash=sum(x["check"] for x in plan), conflicts=conflicts,
               size_unknown=unknown, free_gb=round(free / 1e9, 1), floor_gb=round(floor / 1e9, 1),
               fits=free - total >= floor, dry_run=bool(a.dry_run))
    print(json.dumps(est), flush=True)
    if not plan:
        log_run(con, "fetch", dict(done=0, adopted=adopted, errors=0, dest=str(dest)))
        return 0
    try:
        gate = S.gate(dest, "import", total / S.GB, override=a.storage_override)
    except S.StorageRefused as e:
        log(str(e))
        return 2
    if a.dry_run:
        return 0
    exe = PL.photokit_bin(a.photokit)
    auth = PL.authorization(exe)
    if not auth["access"]:
        log("STOPPED: " + PL.auth_message(auth))
        return 3
    try:
        # Recheck the registered root after Photos authorization, before creating anything.
        S.gate(dest, "import", total / S.GB, override=a.storage_override, quiet=True)
        dest.mkdir(parents=True, exist_ok=True)
        destination = dest.stat()
        if destination.st_dev != gate["device"]:
            raise S.StorageRefused("the import destination changed volumes during setup")
    except (OSError, S.StorageRefused) as e:
        log(f"STOPPED: {e}. Reconnect the working volume and rerun fetch.")
        return 2
    library = PL.library_path()
    started, done_bytes, stats, code = time.time(), 0, dict(done=0, errors=0, adopted_by_hash=0, conflicts=0), 0

    for n, x in enumerate(plan, 1):
        if not directory_matches(dest, destination):
            code = 2
            break
        # Photos keeps a downloaded iCloud original in its library too: both volumes must stay above the floor
        free = min(free_bytes(dest), free_bytes(library if library.exists() else Path.home()))
        if free - x["size"] < floor:
            log(f"stopped before {x['name']}: {gb(free)} free, it needs {gb(x['size'])}, floor {gb(floor)}. "
                "Free space (or lower --floor-gb) and run fetch again; it resumes.")
            code = 4
            break
        if x["check"]:
            try:
                state = adopt_by_hash(con, exe, x, dest / x["name"], a.timeout, stats, destination)
            except FetchCopyChanged as error:
                con.rollback()
                log(str(error))
                code = 2
                break
            if state == "no-access":
                code = 3
                break
            con.commit()
            done_bytes += x["size"]
            log(f"[{n}/{len(plan)}] {state:7} {gb(done_bytes)} of {gb(total)}  ETA {eta(done_bytes, total, started)}")
            continue
        res = PL.export_original(exe, x["photos_id"], x["size"], dest, x["name"], a.timeout,
                                 directory_stat=destination)
        if not directory_matches(dest, destination):
            code = 2
            break
        if res[0] == "no-access":
            log(f"STOPPED: Photos access was lost: {res[1]}")
            code = 3
            break
        target = dest / x["name"]
        if res[0] == "ok" and Path(res[1]) == target:
            try:
                digest, identity = hash_fetch_copy(target, destination, x["size"])
                con.execute("UPDATE assets SET fetch_state='done', local_path=?, local_sha=?, fetch_error=NULL, changed=0 "
                            "WHERE id=?", (str(target), digest, x["id"]))
                check_fetch_copy(target, destination, identity)
            except FetchCopyChanged as error:
                con.rollback()
                log(str(error))
                code = 2
                break
            stats["done"] += 1
            state = "fetched"
        else:
            # iCloud unavailable, network, throttling, a stale id: recorded and retried next run, never "missing"
            stats["errors"] += 1
            why = res[1] if res[0] != "ok" else "export returned an unexpected file path"
            con.execute("UPDATE assets SET fetch_state='error', fetch_error=? WHERE id=?",
                        (f"{res[0]}: {why}"[:400], x["id"]))
            state = "error"
        con.commit()
        done_bytes += x["size"]
        log(f"[{n}/{len(plan)}] {state:7} {gb(done_bytes)} of {gb(total)}  ETA {eta(done_bytes, total, started)}")
    if code == 2:
        log("STOPPED: the working volume or fetched file changed. Restore it and rerun fetch.")
    log_run(con, "fetch", dict(stats, adopted=adopted, dest=str(dest), stopped=code or None))
    print(json.dumps(dict(stats, adopted=adopted, stopped={2: "storage-changed", 3: "no-access", 4: "floor"}.get(code))))
    return code or (1 if stats["errors"] or stats["conflicts"] or conflicts else 0)


def adopt_by_hash(con, exe, x, target, timeout, stats, destination):
    """An existing same-size file is adopted only when its SHA-256 equals a fresh stream of the original."""
    res = PL.hash_original(exe, x["photos_id"], x["size"], timeout)
    if not directory_matches(target.parent, destination):
        raise FetchCopyChanged("the import destination changed during original verification")
    if res[0] == "no-access":
        log(f"STOPPED: Photos access was lost: {res[1]}")
        return "no-access"
    if res[0] != "ok":
        stats["errors"] += 1
        con.execute("UPDATE assets SET fetch_state='error', fetch_error=? WHERE id=?",
                    (f"{res[0]}: could not verify the existing {target.name}: {res[1]}"[:400], x["id"]))
        return "error"
    have, identity = hash_fetch_copy(target, destination, x["size"], read_only_sha=res[1])
    if have == res[1]:
        con.execute("UPDATE assets SET fetch_state='done', local_path=?, local_sha=?, fetch_error=NULL, changed=0 "
                    "WHERE id=?", (str(target), have, x["id"]))
        check_fetch_copy(target, destination, identity)
        stats["adopted_by_hash"] += 1
        return "adopted"
    stats["conflicts"] += 1
    con.execute("UPDATE assets SET fetch_state='conflict', fetch_error=? WHERE id=?",
                (f"conflict: {target.name} has the same size but different bytes than the Photos original; both left "
                 "as they are: move or rename it, then fetch again", x["id"]))
    return "conflict"


# ---------------------------------------------------------------- probe
def probe_one(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
                         capture_output=True, text=True)
    j = json.loads(out.stdout or "{}"); v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    au = any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    if not v:
        return None
    w, h = int(v.get("width", 0)), int(v.get("height", 0)); rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd: rot = int(sd["rotation"])
    if abs(rot) in (90, 270): w, h = h, w
    trc = v.get("color_transfer", ""); pri = v.get("color_primaries", "")
    hdr = "HLG" if trc == "arib-std-b67" else "PQ" if trc == "smpte2084" else ("BT2020?" if pri == "bt2020" else "SDR")
    dv = any("dovi" in json.dumps(sd).lower() or "dolby" in json.dumps(sd).lower() for sd in v.get("side_data_list", []) or [])
    return dict(duration=float(j.get("format", {}).get("duration") or 0), disp_w=w, disp_h=h,
                orientation="portrait" if h > w else "landscape" if w > h else "square",
                fps=v.get("avg_frame_rate"), codec=v.get("codec_name"), pix_fmt=v.get("pix_fmt"),
                color_transfer=trc, color_primaries=pri, hdr=hdr + ("+DV" if dv else ""), audio=int(au))


def probe(con, a):
    need("ffprobe", "Install FFmpeg (macOS: brew install ffmpeg) and retry.")
    rows = con.execute("SELECT id, local_path, kind FROM assets WHERE fetch_state='done' AND probe_state!='done'").fetchall()

    def job(r):
        aid, p, kind = r
        if kind != "video" or not p or not os.path.exists(p): return aid, None
        return aid, probe_one(p)
    n = 0
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        for aid, res in ex.map(job, rows):
            if res:
                con.execute("UPDATE assets SET " + ",".join(f"{k}=?" for k in res) + ", probe_state='done' WHERE id=?",
                            list(res.values()) + [aid]); n += 1
                # sources without their own metadata (fs) get the probed duration in meta, which triage and
                # boundaries read; a source-reported duration (Photos) is never replaced
                con.execute("UPDATE assets SET meta=json_set(coalesce(meta,'{}'),'$.duration',?) WHERE id=? "
                            "AND json_extract(coalesce(meta,'{}'),'$.duration') IS NULL", (res["duration"], aid))
            else:
                con.execute("UPDATE assets SET probe_state='skip' WHERE id=?", (aid,))
    con.commit(); print(json.dumps(dict(probed=n, considered=len(rows))))


def decode_stamp(st):
    return f"{st.st_dev}:{st.st_ino}:{st.st_size}:{st.st_mtime_ns}:{st.st_ctime_ns}"


def decode(con, _args):
    need("ffmpeg", "Install FFmpeg (macOS: brew install ffmpeg) and retry.")
    rows = con.execute("SELECT id, local_path, decode_state, decode_stamp FROM assets WHERE fetch_state='done' "
                       "AND local_path IS NOT NULL AND privacy='ok' ORDER BY id").fetchall()
    counts = dict(sampled=0, reused=0, errors=0)
    for aid, local_path, state, old_stamp in rows:
        path = Path(local_path).resolve()
        stamp = None
        try:
            stamp = decode_stamp(path.stat())
            if stamp == old_stamp and state == "sampled":
                counts["reused"] += 1
                continue
            sample = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", path,
                                     "-map", "0:v:0", "-vf", "scale=2:2,format=gray", "-frames:v", "1",
                                     "-threads", "1", "-f", "rawvideo", "-"], capture_output=True, timeout=30)
            if sample.returncode or sample.stderr or len(sample.stdout) != 4:
                raise ValueError("could not decode a picture sample")
            if stamp != decode_stamp(path.stat()):
                raise ValueError("media changed during sample decode")
            state, error = "sampled", None
            counts["sampled"] += 1
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            state, error = "error", str(e)[:400]
            counts["errors"] += 1
        sound = con.execute("SELECT src FROM segments WHERE asset_id=? AND kind='sound' LIMIT 1", (aid,)).fetchone()
        if sound:
            try:
                current = "sound-analysis:" + PL.sha256_file(path)
            except OSError:
                current = None
            if sound[0] != current:
                con.execute("DELETE FROM segments WHERE asset_id=? AND kind='sound'", (aid,))
        con.execute("UPDATE assets SET decode_state=?, decode_stamp=?, decode_error=? WHERE id=?",
                    (state, stamp, error, aid))
        con.commit()
    print(json.dumps(counts))
    return int(bool(counts["errors"]))


def index_sound(con, a):
    row = con.execute("SELECT local_path, duration FROM assets WHERE id=? AND fetch_state='done' "
                      "AND probe_state='done' AND privacy='ok' AND audio=1", (a.asset,)).fetchone()
    if not row or not row[0] or not row[1]:
        sys.exit("sound indexing needs an available, probed audio-bearing catalogue asset")
    path, duration = Path(row[0]), row[1]
    try:
        before = decode_stamp(path.stat())
        if PL.sha256_file(path) != a.sha256:
            raise ValueError("asset bytes differ from the sound analysis input SHA-256")
        dataset = [json.loads(line) for line in Path(a.events).read_text().splitlines() if line.strip()]
        matches = [record for record in dataset if isinstance(record, dict) and record.get("clip") == a.asset]
        if len(matches) != 1 or not isinstance(matches[0].get("events"), list):
            raise ValueError("sound event file needs exactly one row named by the catalogue asset ID")
        if matches[0].get("media_sha256") != a.sha256:
            raise ValueError("sound events do not record the current media SHA-256")
        samples = {}
        for event in matches[0]["events"]:
            if not isinstance(event, dict):
                raise ValueError("invalid acoustic event")
            t, labels = event.get("t"), event.get("c")
            if type(t) not in (int, float) or not math.isfinite(t) or not 0 <= t < duration or not isinstance(labels, dict):
                raise ValueError("invalid acoustic sample time or labels")
            for label, score in labels.items():
                if not label.strip() or type(score) not in (int, float) or not 0 <= score <= 1:
                    raise ValueError("invalid acoustic label or confidence")
                key = (t, label)
                samples[key] = max(score, samples.get(key, 0))
        if decode_stamp(path.stat()) != before:
            raise ValueError("asset changed while indexing acoustic events")
    except (OSError, ValueError) as e:
        sys.exit(f"sound: {e}")
    source = f"sound-analysis:{a.sha256}"
    with con:
        con.execute("DELETE FROM segments WHERE asset_id=? AND kind='sound'", (a.asset,))
        con.executemany("INSERT INTO segments(asset_id,t0,t1,kind,text,conf,src) VALUES(?,?,?,'sound',?,?,?)",
                        ((a.asset, t, t, label, score, source) for (t, label), score in sorted(samples.items())))
    print(json.dumps({"sound_samples": len(samples), "asset": a.asset}))


# ---------------------------------------------------------------- posters (experimental)
def posters(con, a):
    """Poster frames for assets that have no source preview (the fs source). Photos keep their own."""
    dest = private_out(a.dest)
    roots = [Path(json.loads(d)["dir"]) for (d,) in con.execute("SELECT detail FROM runs WHERE cmd='discover'")
             if json.loads(d).get("source") == "fs"]
    for r in roots:
        if dest == r or r in dest.parents:
            sys.exit(f"REFUSING: {dest} is inside the source folder {r}; keep posters under <project>/.film-editor/")
    rows = con.execute("SELECT id, kind, local_path, duration FROM assets WHERE fetch_state='done' AND "
                       + ("1=1" if a.force else "poster IS NULL")).fetchall()
    if any(k == "video" for _, k, _, _ in rows):
        need("ffmpeg", "Install FFmpeg (macOS: brew install ffmpeg) and retry.")
    dest.mkdir(parents=True, exist_ok=True)
    made = 0
    for aid, kind, path, dur in rows:
        if not path or not os.path.exists(path):
            continue
        if kind == "photo":
            con.execute("UPDATE assets SET poster=? WHERE id=?", (path, aid)); made += 1   # read in place, downscaled by the sheet
            continue
        out = dest / (re.sub(r"[^A-Za-z0-9_-]", "_", aid.split(":")[-1]) + ".jpg")
        t = round(min(1.0, (dur or 2) / 3), 2)
        r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", str(t), "-i", path, "-frames:v", "1",
                            "-vf", "scale='if(gt(iw,ih),480,-2)':'if(gt(iw,ih),-2,480)'", "-q:v", "5", str(out)],
                           capture_output=True, text=True)
        if r.returncode == 0 and out.exists():
            con.execute("UPDATE assets SET poster=? WHERE id=?", (str(out), aid)); made += 1
    con.commit(); log_run(con, "posters", dict(made=made, dest=str(dest))); print(json.dumps(dict(posters=made, considered=len(rows))))


# ---------------------------------------------------------------- privacy
def split(s):
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def privacy(con, a):
    for ref in split(a.hold):
        con.execute("UPDATE assets SET privacy='manual', privacy_reason=? WHERE id=? OR code=?",
                    (a.reason or "manual hold", ref, ref))
    for ref in split(a.release):
        con.execute("UPDATE assets SET privacy='ok', privacy_reason=? WHERE id=? OR code=?",
                    (f"released: {a.reason or 'by the director'}", ref, ref))
    manual = lambda: con.execute("SELECT count(*) FROM assets WHERE privacy='manual'").fetchone()[0]
    if (a.hold or a.release) and a.hold_albums is None and a.hold_words is None:
        con.commit(); print(json.dumps(dict(manual=manual()))); return   # manual change only: rule holds untouched
    # rule pass: holds are recomputed from the lists given now (pass the full lists every time)
    albums = [s.lower() for s in split(a.hold_albums)]
    words = [s.lower() for s in split(a.hold_words)]
    n = 0
    for aid, al, cap, lab, hid, why in con.execute(
            "SELECT id, albums, ai_caption, labels, hidden, privacy_reason FROM assets WHERE privacy!='manual'").fetchall():
        if (why or "").startswith("released:"):
            continue                                   # the director's release outlasts later rule runs
        reasons = []
        if hid: reasons.append("hidden in Photos")
        for x in json.loads(al or "[]"):
            if x.lower() in albums: reasons.append(f"album:{x}")
        text = f"{cap or ''} {lab or ''}".lower()
        for w in words:
            if re.search(r"\b" + re.escape(w) + r"\b", text): reasons.append(f"word:{w}")
        state = "hold" if reasons else "ok"
        con.execute("UPDATE assets SET privacy=?, privacy_reason=? WHERE id=?", (state, "; ".join(reasons) or None, aid))
        n += state == "hold"
    con.commit()
    print(json.dumps(dict(held=n, manual=manual())))


# ---------------------------------------------------------------- photos_verify evidence and duplicates
def evidence(con, a):
    """photos-verified evidence (photos_verify.py results; the file unchanged since) for files inside the project."""
    import photos_verify as PV
    root = Path(a.project).expanduser().resolve()
    cache = PV.evidence_map(root)
    verified = considered = 0
    for aid, path in con.execute("SELECT id, local_path FROM assets WHERE local_path IS NOT NULL").fetchall():
        try:
            rel = Path(path).resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        considered += 1
        ev = PV.photos_evidence(root, rel, _cache=cache)
        con.execute("UPDATE assets SET photos_evidence=? WHERE id=?",
                    (f"{ev['evidence']} {ev['verified_at']}" if ev else None, aid))
        verified += bool(ev)
    con.commit()
    res = dict(considered=considered, photos_verified=verified, note=PV.EVIDENCE_NOTE)
    log_run(con, "evidence", res); print(json.dumps(res))


def dupes(con, a):
    """Exact: the same managed-copy quick hash. Candidates: the same file name and size (for example a folder asset
    that is also in Photos); photos_verify.py verify confirms byte identity."""
    exact = [dict(sha=s, ids=ids.split(",")) for s, ids in con.execute(
        "SELECT local_sha, group_concat(id) FROM assets WHERE local_sha IS NOT NULL GROUP BY local_sha "
        "HAVING count(*) > 1 ORDER BY local_sha")]
    cands = [dict(name=n, size=sz, sources=src.split(","), ids=ids.split(",")) for n, sz, src, ids in con.execute(
        "SELECT lower(original_filename), filesize, group_concat(DISTINCT source), group_concat(id) FROM assets "
        "WHERE original_filename IS NOT NULL AND filesize > 0 GROUP BY 1, 2 HAVING count(*) > 1 ORDER BY 1")]
    print(json.dumps(dict(exact=exact, same_name_and_size=cands,
                          note="name and size are candidates only; photos_verify.py verify compares SHA-256"),
                     ensure_ascii=False, indent=1))


# ---------------------------------------------------------------- status
def status(con, a):
    q = lambda s: con.execute(s).fetchall()
    out = {
        "assets": q("SELECT kind, count(*), round(sum(filesize)/1e9,2) FROM assets GROUP BY kind"),
        "enumeration": q("SELECT source, kind, in_cloud_only, count(*) FROM assets GROUP BY 1,2,3"),
        "fetch": q("SELECT kind, fetch_state, count(*) FROM assets GROUP BY 1,2"),
        "probe": q("SELECT probe_state, count(*) FROM assets WHERE kind='video' GROUP BY 1"),
        "decode": q("SELECT kind, decode_state, count(*) FROM assets GROUP BY 1,2"),
        "tech": q("SELECT tech_state, count(*) FROM assets WHERE kind='video' GROUP BY 1"),
        "transcribe": q("SELECT transcribe_state, count(*) FROM assets WHERE kind='video' GROUP BY 1"),
        "visual": q("SELECT visual_state, count(*) FROM assets WHERE kind='video' GROUP BY 1"),
        "privacy_hold": q("SELECT privacy, count(*) FROM assets WHERE privacy!='ok' GROUP BY 1"),
        "changed": q("SELECT count(*) FROM assets WHERE changed=1"),
        "fetch_errors": q("SELECT count(*) FROM assets WHERE fetch_state='error'"),
        "photos_verified": q("SELECT count(*) FROM assets WHERE photos_evidence IS NOT NULL"),
        "hdr": q("SELECT hdr, count(*) FROM assets WHERE kind='video' AND probe_state='done' GROUP BY 1"),
        "orientation": q("SELECT orientation, count(*), round(sum(duration)/60,1) FROM assets WHERE probe_state='done' GROUP BY 1"),
        "moments": q("SELECT tier, count(*) FROM moments GROUP BY 1"),
        "segments": q("SELECT kind, count(*) FROM segments GROUP BY 1"),
    }
    print(json.dumps(out, ensure_ascii=False, indent=1))


READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def read_only_authorizer(action, *_):
    """Only reading: ATTACH, DETACH, PRAGMA, transactions and every write are denied before they run."""
    return sqlite3.SQLITE_OK if action in READ_ACTIONS else sqlite3.SQLITE_DENY


def query(a):
    """Read-only: the catalogue is opened with mode=ro (never created) and an authorizer allows only reads."""
    p = Path(a.catalog).expanduser().resolve()
    if not p.is_file():
        sys.exit(f"no catalogue at {p}")
    con = sqlite3.connect(f"{p.as_uri()}?mode=ro", uri=True, timeout=30)
    con.set_authorizer(read_only_authorizer)
    try:
        for r in con.execute(a.sql):
            print("\t".join("" if v is None else str(v) for v in r))
    except sqlite3.Error as e:
        sys.exit(f"query refused (read-only: SELECT only) or failed: {e}")
    finally:
        con.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    for name in ("init", "discover", "fetch", "probe", "decode", "sound", "posters", "status", "privacy", "evidence", "dupes", "query"):
        p = sp.add_parser(name); p.add_argument("catalog")
        if name in ("discover", "fetch"):
            p.add_argument("--photokit", help="PhotoKit helper binary (default: compile scripts/photos_kit.swift)")
        if name == "discover":
            p.add_argument("--source", choices=["photos", "fs"], required=True)
            p.add_argument("--via", choices=["auto", "index", "osxphotos"], default="auto",
                           help="photos metadata: the PhotoKit index, osxphotos, or the index enriched by osxphotos")
            p.add_argument("--from", dest="from_date"); p.add_argument("--to", dest="to_date", help="exclusive")
            p.add_argument("--videos-only", action="store_true"); p.add_argument("--library"); p.add_argument("--dir")
            p.add_argument("--refresh", action="store_true", help="rebuild the PhotoKit index first")
            p.add_argument("--max-age-hours", type=float, default=24.0)
        if name == "fetch":
            p.add_argument("--dest", required=True); p.add_argument("--ids-file"); p.add_argument("--limit", type=int)
            p.add_argument("--kind", choices=["video", "photo"])
            p.add_argument("--floor-gb", type=float, help="free-space floor (default: storage policy warning tier)")
            p.add_argument("--timeout", type=int, default=3600, help="seconds per original before it is an error")
            p.add_argument("--dry-run", action="store_true", help="estimate and gate only; Photos is not asked")
            p.add_argument("--recheck", action="store_true", help="also re-hash managed copies already fetched")
            p.add_argument("--storage-override", action="store_true",
                           help="run although the storage gate refuses (only on the director's explicit word)")
        if name == "posters":
            p.add_argument("--dest", required=True); p.add_argument("--force", action="store_true")
        if name == "sound":
            p.add_argument("--asset", required=True)
            p.add_argument("--sha256", required=True, help="SHA-256 of the bytes that were analysed")
            p.add_argument("--events", required=True, help="action_events.py --analyse JSONL keyed by catalogue asset ID")
        if name == "privacy":
            p.add_argument("--hold-albums"); p.add_argument("--hold-words")
            p.add_argument("--hold", help="ids or codes to hold manually (comma-separated)")
            p.add_argument("--release", help="ids or codes the director releases (comma-separated)")
            p.add_argument("--reason")
        if name == "evidence":
            p.add_argument("--project", required=True)
        if name == "query":
            p.add_argument("sql")
    a = ap.parse_args(argv)
    if a.cmd == "query":
        return query(a) or 0
    con = db(a.catalog)
    if a.cmd == "discover":
        return (discover_photos if a.source == "photos" else discover_fs)(con, a) or 0
    return {"init": lambda c, a: print("ok"), "fetch": fetch, "probe": probe, "decode": decode, "sound": index_sound,
            "posters": posters, "status": status,
            "privacy": privacy, "evidence": evidence, "dupes": dupes}[a.cmd](con, a) or 0


if __name__ == "__main__":
    sys.exit(main())
