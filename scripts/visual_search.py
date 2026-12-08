#!/usr/bin/env python3
"""Local visual search over a media library: label and similarity index over keyframes (SPLICE87). macOS.

Find a described shot in a library too big to view clip by clip, before opening anything. Analysis is Apple's
on-device Vision framework through scripts/visual_index.swift (compiled once by swift_tools.py): no model download,
no Python dependency, no network. Nothing is uploaded and no URL is ever opened.

  visual_search.py index PATH... [--library | --index DIR | --project ROOT] [--catalog CAT] [--max-frames 12]
                                 [--scene 0.3] [--ocr] [--faces] [--limit N] [--force]
  visual_search.py query "boats on a canal at sunset" [--library] [--source NAME] [--top 10] [--frames] [--json]
  visual_search.py similar FRAME [--top 10] [--json]     FRAME: a frame id, CLIP@SECONDS, or an image file
  visual_search.py explain "text" [--frame ID] [--json]   how the words became labels, and what each frame matched
  visual_search.py dupes [--threshold 0.5] [--json]       exact and near-duplicate groups (never deletes anything)
  visual_search.py labels [--grep WORD]                    the label vocabulary Vision exposes on this Mac
  visual_search.py status

What it is. Vision's VNClassifyImageRequest scores every frame against a fixed taxonomy of about 1300 labels
(boat, water_body, structure, cityscape, people, sunset_sunrise...). `query` splits the text into concepts and
maps each onto that vocabulary (exact label, a word inside a label, a compound such as sail+boat, adjacent words
such as blue+sky, plural stems and a small synonym table). Frames that match every concept come first (AND); when
none does, frames matching some of them follow (OR fallback), ranked by weighted concept coverage (a concept that
few frames match weighs more) and then by confidence. A word with no Vision label is reported, not guessed: search
for it by contact-sheet review instead. This is label-vocabulary search, NOT open-vocabulary (CLIP) search:
relations ("a boy left of a dog"), actions, counts, colours and named places or people do not match. `similar`
ranks frames by the distance between VNGenerateImageFeaturePrintRequest vectors ("more like this").

Indexes. A production index: <project>/.film-editor/visual-index/ (--project, else the current folder), or beside a
catalogue's .film-editor/ with --catalog, or --index DIR. The library index (--library): <data home>/visual-library/,
one index across every production and folder ever added, each file tagged with its production (the nearest folder
holding .film-editor/ or CLAUDE.md) or else the folder given. An index is one SQLite file plus 512 px keyframe
thumbnails, mode 0600 in 0700 folders; never written inside the skill repository, a .photoslibrary package or a
Film Vault, never beside the source media (Vault sources can be read).

Incremental. A file is skipped while its path, size and mtime are unchanged; otherwise its SHA-256 decides. A file
that vanished from a folder being indexed is marked missing (its row and frames are kept, it leaves query results);
a new file whose hash matches a missing one is recorded as moved, without re-analysis; a missing file that comes
back is restored. Each file commits on its own, so an interrupted run resumes where it stopped. With --catalog,
assets on a privacy hold are never indexed, and an indexed asset that is later held has its frames and thumbnails
removed (reported as held_removed).

Keyframes. Videos are sampled at scene changes (ffmpeg's scene score, --scene) plus a floor interval (duration /
--max-frames, at least 2 s), thinned evenly to --max-frames per file; a keyframe whose feature print is within
DUP_DISTANCE (0.2) of the previous kept one is dropped. A photograph gives one frame.

Duplicates. `dupes` groups files with the same SHA-256 (exact) and files with any pair of frames closer than
--threshold (near: re-encodes, resizes, light crops and grades; default NEAR_DUP_DISTANCE 0.5, measured, see the
constant). Groups are candidates for the director; nothing is ever deleted or moved.

Requires macOS with swiftc (Xcode Command Line Tools) for analysis and ffmpeg/ffprobe for videos. --helper EXE
replaces the Swift helper (tests use a fake). Standard library only.
"""
import argparse
import array
import base64
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from splice_home import data_home  # noqa: E402

VIDEO_EXT = {".mov", ".mp4", ".m4v", ".mts", ".avi", ".mkv"}
PHOTO_EXT = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".dng", ".tif", ".tiff"}
PHOTO_BATCH = 48
DUP_DISTANCE = 0.2   # within one video: a later keyframe this close to the previous kept one is dropped
# Across files (`dupes`): measured on macOS 26 with one public-domain photograph, its re-encodes, resizes, a 95 % crop,
# a grade and a mirror lay at 0.03-0.47; other framings of the same scene at 0.57-0.81; unrelated images 0.86-1.20.
NEAR_DUP_DISTANCE = 0.5
VAULT_MARKER = ".film-editor-vault.json"
FALLBACK = ("no Vision label: not searched; look for it by contact-sheet review (triage_sheets.py / deep_sheets.py) "
            "or ask the director")
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE, clip TEXT, kind TEXT,
  size INTEGER, mtime REAL, hash TEXT, duration REAL, state TEXT DEFAULT 'pending', error TEXT, indexed TEXT);
CREATE TABLE IF NOT EXISTS frames(id INTEGER PRIMARY KEY AUTOINCREMENT, file_id INTEGER, t REAL, thumb TEXT,
  w INTEGER, h INTEGER, fp BLOB, faces INTEGER, text TEXT);
CREATE TABLE IF NOT EXISTS labels(frame_id INTEGER, label TEXT, conf REAL);
CREATE INDEX IF NOT EXISTS lab_label ON labels(label);
CREATE INDEX IF NOT EXISTS lab_frame ON labels(frame_id);
CREATE INDEX IF NOT EXISTS fr_file ON frames(file_id);
"""
EXTRA_COLS = (("root", "TEXT"), ("source", "TEXT"), ("moved_from", "TEXT"), ("missing_since", "TEXT"))

# Everyday words a director uses, mapped onto identifiers Vision's taxonomy actually has. Entries absent from this
# Mac's vocabulary are dropped at query time, so the table cannot invent a label.
SYNONYMS = {
    "building": ["structure", "house_single", "apartment", "domicile", "skyscraper", "tower", "castle", "cityscape",
                 "storefront", "dome", "belltower", "clock_tower"],
    "architecture": ["structure", "building", "arch", "dome", "tower", "cityscape", "monument"],
    "house": ["house_single", "domicile", "apartment"], "home": ["house_single", "domicile", "interior_room"],
    "city": ["cityscape", "street", "skyscraper", "alley", "sidewalk", "crosswalk"], "town": ["cityscape", "street", "alley"],
    "urban": ["cityscape", "street", "skyscraper"], "church": ["structure", "belltower", "dome", "stained_glass"],
    "water": ["water_body", "liquid", "lake", "river", "ocean", "waterways"],
    "sea": ["ocean", "water_body", "shore", "beach", "harbour"], "canal": ["waterways", "river", "water_body"],
    "ship": ["watercraft", "boat", "cruise_ship", "warship", "yacht", "barge"],
    "boat": ["watercraft", "rowboat", "sailboat", "speedboat", "canoe", "yacht", "kayak", "barge"],
    "gondola": ["watercraft", "boat", "canoe", "rowboat"], "port": ["harbour", "dock", "pier"],
    "person": ["people", "adult", "child", "baby", "teen", "crowd"], "man": ["people", "adult"],
    "woman": ["people", "adult"], "kid": ["child", "baby", "people"], "child": ["child", "baby"],
    "family": ["people", "child", "adult"], "crowd": ["crowd", "people"],
    "car": ["automobile", "suv", "sportscar", "van", "convertible"], "plane": ["airplane", "aircraft"],
    "sunset": ["sunset_sunrise"], "sunrise": ["sunset_sunrise"], "dusk": ["sunset_sunrise"], "dawn": ["sunset_sunrise"],
    "night": ["night_sky"], "stars": ["night_sky", "celestial_body"], "mountain": ["mountain", "hill", "cliff"],
    "snow": ["snow", "winter_sport", "frozen"], "winter": ["snow", "winter_sport", "frozen"],
    "forest": ["forest", "tree", "foliage", "jungle"], "woods": ["forest", "tree"], "tree": ["tree", "foliage"],
    "flower": ["flower", "blossom", "flower_arrangement"], "road": ["road", "street", "dirt_road", "path"],
    "food": ["food", "meal", "dessert", "baked_goods"], "meal": ["food"], "dinner": ["food", "dining_room"],
    "party": ["celebration", "birthday_cake", "balloon"], "birthday": ["birthday_cake", "celebration", "candle"],
    "dog": ["dog", "canine"], "puppy": ["dog", "canine"], "cat": ["cat", "feline", "kitten"],
    "pool": ["pool", "swimming"], "swim": ["swimming", "pool"], "beach": ["beach", "shore", "sand", "ocean"],
    "sky": ["sky", "blue_sky", "cloudy"], "clouds": ["cloudy", "sky"], "train": ["train", "train_real", "railroad"],
    "kitchen": ["kitchen", "kitchen_room"], "inside": ["interior_room"], "indoors": ["interior_room"],
    "outside": ["outdoor"], "outdoors": ["outdoor"], "bike": ["bicycle", "cycling"], "music": ["music", "concert",
    "musical_instrument"], "statue": ["statue", "sculpture", "monument"], "bridge": ["bridge"],
}
STOP = {"a", "an", "the", "of", "on", "in", "at", "with", "and", "or", "to", "by", "for", "from", "some", "shot",
        "shots", "clip", "clips", "scene", "frame", "photo", "picture", "image", "footage", "video", "near", "over",
        "under", "is", "are", "my", "our", "this", "that", "where", "there", "find", "show", "me", "any", "into",
        "onto", "while", "who", "which", "its", "their", "his", "her", "we", "us", "i", "it", "be", "being"}
W_EXACT, W_PART, W_COMPOUND, W_SYNONYM = 1.0, 0.9, 0.75, 0.8


# ---------------------------------------------------------------- paths and safety
def vault_roots():
    """The registered Film Vault root (FILM_EDITOR_HOME/vault.json), if any."""
    try:
        root = json.loads((data_home() / "vault.json").read_text(encoding="utf-8")).get("root")
        return [Path(root).resolve()] if root else []
    except (OSError, ValueError, AttributeError):
        return []


def refuse_private(p):
    """A path an index may be WRITTEN to: not a Photos library, not the skill repository, not a Film Vault."""
    p = Path(p).expanduser().resolve()
    if any(part.endswith(".photoslibrary") for part in p.parts):
        sys.exit(f"REFUSING: {p} is inside a Photos library package; keep the index under <project>/.film-editor/")
    if p == SKILL_ROOT or SKILL_ROOT in p.parents:
        sys.exit(f"REFUSING: {p} is inside the skill repository; the index holds private frames, keep it under "
                 "<project>/.film-editor/, the data home (--library) or give --index")
    for v in vault_roots():
        if p == v or v in p.parents:
            sys.exit(f"REFUSING: {p} is inside the Film Vault ({v}); indexes are written locally (--library), the "
                     "vault's media can be indexed read-only")
    for anc in [p, *p.parents]:
        if (anc / VAULT_MARKER).is_file():
            sys.exit(f"REFUSING: {p} is inside a Film Vault ({anc}); indexes are written locally (--library)")
    return p


def index_dir(a):
    if getattr(a, "library", False):
        return refuse_private(data_home() / "visual-library")
    if getattr(a, "index", None):
        return refuse_private(a.index)
    cat = getattr(a, "catalog", None)
    if cat:
        return refuse_private(catalog_base(cat) / "visual-index")
    return refuse_private(Path(getattr(a, "project", None) or os.getcwd()) / ".film-editor" / "visual-index")


def catalog_base(cat):
    c = Path(cat).expanduser().resolve()
    return c.parent.parent if c.parent.name == "catalog" else c.parent


def private_files(d):
    """Owner-only: 0700 folders, 0600 files (SQLite, its WAL/SHM, thumbnails)."""
    for f in d.glob("visual_index.sqlite*"):
        os.chmod(f, 0o600)


def open_db(d, create=False):
    f = d / "visual_index.sqlite"
    if not create and not f.is_file():
        sys.exit(f"no visual index at {d} (run `visual_search.py index ...` first, or give --index / --library)")
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    con = sqlite3.connect(str(f), timeout=60)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(files)")}
    for c, t in EXTRA_COLS:
        if c not in have:
            con.execute(f"ALTER TABLE files ADD COLUMN {c} {t}")
    con.commit()
    private_files(d)
    return con


def need(tool, hint):
    if not shutil.which(tool):
        sys.exit(f"missing dependency: {tool} not found. {hint}")


def helper_cmd(a):
    if getattr(a, "helper", None):
        return [str(Path(a.helper).resolve())]
    import swift_tools
    return [swift_tools.compiled("visual_index", "visual search (Apple Vision labels and feature prints)")]


def content_hash(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- inputs
def production_of(p, root):
    """Name of the production holding p (nearest folder with .film-editor/ or CLAUDE.md), else the folder given."""
    home = Path.home().resolve()
    for anc in p.parents:
        if anc == home or anc == anc.parent:
            break
        if (anc / ".film-editor").is_dir() or (anc / "CLAUDE.md").is_file():
            return anc.name
    return root.name if root.is_dir() else root.parent.name


def walk(paths, idx):
    """[(file, root)] for every video and photograph under the given files and folders."""
    out = []
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if p.is_file():
            out.append((p, p))
            continue
        if not p.is_dir():
            print(f"skipped (not found): {p}", file=sys.stderr)
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and not x.endswith(".photoslibrary")
                             and Path(root, x).resolve() != idx)
            out += [(Path(root, f), p) for f in sorted(files) if not f.startswith(".")]
    return [(f, r) for f, r in out if f.suffix.lower() in VIDEO_EXT | PHOTO_EXT]


def from_catalog(cat):
    """([(path, clip id)] of catalogued assets on disk with no privacy hold, [held paths], number held)."""
    con = sqlite3.connect(f"file:{Path(cat).resolve()}?mode=ro", uri=True)
    rows = con.execute("SELECT id, COALESCE(NULLIF(local_path,''), source_path), privacy FROM assets").fetchall()
    con.close()
    held = [Path(p).resolve() for _, p, pr in rows if (pr or "ok") != "ok" and p]
    ok = [(Path(p), aid) for aid, p, pr in rows if (pr or "ok") == "ok" and p and os.path.isfile(p)]
    return ok, held, sum(1 for _, _, pr in rows if (pr or "ok") != "ok")


# ---------------------------------------------------------------- keyframes
def probe_duration(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return None


def keyframes(p, dest, max_frames, scene, duration):
    """[(t, jpeg)] at scene changes plus a floor interval, thinned evenly to max_frames; 512 px thumbnails."""
    gap = max((duration or 0) / max(max_frames, 1), 2.0)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="vs-frames-", dir=dest.parent))
    try:
        sel = f"select='eq(n\\,0)+gt(scene\\,{scene})+gte(t-prev_selected_t\\,{gap:.3f})'"
        scale = "scale='if(gt(iw,ih),512,-2)':'if(gt(iw,ih),-2,512)'"
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(p), "-an", "-vf", f"{sel},showinfo,{scale}",
                            "-fps_mode", "vfr", "-q:v", "4", str(tmp / "f_%05d.jpg")], capture_output=True, text=True)
        times = [float(m) for m in re.findall(r"\bpts_time:\s*([0-9.]+)", r.stderr)]
        files = sorted(tmp.glob("f_*.jpg"))
        if r.returncode or not files:
            raise RuntimeError(f"ffmpeg: {(r.stderr or '').strip()[-300:] or 'no frames'}")
        pairs = list(zip(times, files))
        if len(pairs) > max_frames:
            step = (len(pairs) - 1) / max(max_frames - 1, 1)
            pairs = [pairs[round(i * step)] for i in range(max_frames)] if max_frames > 1 else pairs[:1]
        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
        out = []
        for t, f in pairs:
            target = dest / f"{int(round(t * 1000)):09d}.jpg"
            os.replace(f, target)
            os.chmod(target, 0o600)
            out.append((round(t, 3), target))
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def analyse(helper, items, a):
    """items: [(key, image, thumb_out or '')] -> {key: record} from the Vision helper."""
    with tempfile.TemporaryDirectory(prefix="vs-batch-") as t:
        lst, out = Path(t) / "list.tsv", Path(t) / "out.jsonl"
        lst.write_text("".join(f"{k}\t{img}\t{th}\n" for k, img, th in items), encoding="utf-8")
        cmd = helper + ["analyze", str(lst), str(out)] + (["--ocr"] if a.ocr else []) + (["--faces"] if a.faces else [])
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode:
            raise RuntimeError(f"visual_index failed: {(r.stderr or r.stdout).strip()[-400:]}")
        recs = {}
        for line in out.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                recs[rec["key"]] = rec
        return recs


def store_frame(con, fid, t, thumb, rec):
    if Path(thumb).is_file():
        os.chmod(thumb, 0o600)
    fp = base64.b64decode(rec["fp"]) if rec.get("fp") else None
    cur = con.execute("INSERT INTO frames(file_id, t, thumb, w, h, fp, faces, text) VALUES(?,?,?,?,?,?,?,?)",
                      (fid, t, str(thumb), rec.get("w"), rec.get("h"), fp, rec.get("faces"),
                       "\n".join(rec["text"]) if rec.get("text") else None))
    con.executemany("INSERT INTO labels(frame_id, label, conf) VALUES(?,?,?)",
                    [(cur.lastrowid, lab, float(c)) for lab, c in rec.get("labels") or []])


def drop_frames(con, fid, thumbs):
    con.execute("DELETE FROM labels WHERE frame_id IN (SELECT id FROM frames WHERE file_id=?)", (fid,))
    con.execute("DELETE FROM frames WHERE file_id=?", (fid,))
    shutil.rmtree(thumbs / str(fid), ignore_errors=True)


def vocabulary(con, helper=None):
    row = con.execute("SELECT value FROM meta WHERE key='vocabulary'").fetchone()
    if row:
        return json.loads(row[0])
    if helper is None:
        return []
    r = subprocess.run(helper + ["labels"], capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"visual_index labels failed: {(r.stderr or '').strip()[-300:]}")
    vocab = json.loads(r.stdout)
    con.execute("INSERT OR REPLACE INTO meta VALUES('vocabulary', ?)", (json.dumps(vocab),))
    con.commit()
    return vocab


def cmd_index(a):
    idx = index_dir(a)
    con = open_db(idx, create=True)
    thumbs = idx / "thumbs"
    thumbs.mkdir(mode=0o700, exist_ok=True)
    items = [(p, None, str(r), production_of(p, r)) for p, r in walk(a.paths, idx)]
    roots = sorted({str(Path(x).expanduser().resolve()) for x in a.paths if Path(x).expanduser().is_dir()})
    held_paths, held = [], 0
    if a.catalog:
        got, held_paths, held = from_catalog(a.catalog)
        base = catalog_base(a.catalog)
        croot = f"catalog:{Path(a.catalog).resolve()}"
        cname = base.parent.name if base.name == ".film-editor" else base.name
        items += [(p, aid, croot, cname) for p, aid in got]
        roots.append(croot)
    seen, todo = set(), []
    for p, clip, root, source in items:
        p = Path(p).resolve()
        if str(p) in seen or p == idx or idx in p.parents:
            continue
        seen.add(str(p))
        todo.append((p, clip or p.name, root, source))
    if any(p.suffix.lower() in VIDEO_EXT for p, *_ in todo):
        need("ffmpeg", "Videos need FFmpeg (macOS: brew install ffmpeg).")
        need("ffprobe", "Videos need FFmpeg (macOS: brew install ffmpeg).")
    helper = helper_cmd(a)
    vocabulary(con, helper)
    stats = dict(considered=len(todo), indexed=0, unchanged=0, moved=0, restored=0, missing=0, errors=0, frames=0,
                 held_back=held, held_removed=0)

    # a privacy hold set after indexing: the asset's frames and thumbnails go, its row says why
    for hp in held_paths:
        row = con.execute("SELECT id FROM files WHERE path=? AND state!='held'", (str(hp),)).fetchone()
        if row:
            drop_frames(con, row[0], thumbs)
            con.execute("UPDATE files SET state='held', error='privacy hold in the catalogue' WHERE id=?", (row[0],))
            con.commit()
            stats["held_removed"] += 1

    # files under a scanned root that are no longer on disk: candidates for a move, else missing
    vanished = {}
    for root in roots:
        like = root if root.startswith("catalog:") else None
        prefix = root.rstrip("/") + "/"
        rows = con.execute("SELECT id, path, hash, state FROM files WHERE state IN ('done','error','pending') AND "
                           + ("root=?" if like else "(root=? OR substr(path, 1, ?)=?)"),
                           (root,) if like else (root, len(prefix), prefix)).fetchall()
        for fid, path, h, state in rows:
            if path not in seen and not os.path.exists(path):
                vanished[fid] = (path, h if state == "done" else None)   # only a complete row can be moved

    pending_photos = []

    def prepare(p, clip, root, source):
        """The file's row id if it needs (re)analysis, else None."""
        st = p.stat()
        row = con.execute("SELECT id, size, mtime, hash, state FROM files WHERE path=?", (str(p),)).fetchone()
        reusable = row and not a.force and row[4] in ("done", "missing")
        if reusable and row[1] == st.st_size and abs((row[2] or 0) - st.st_mtime) < 1e-6:
            if row[4] == "missing":
                stats["restored"] += 1
            con.execute("UPDATE files SET state='done', missing_since=NULL, root=?, source=?, clip=? WHERE id=?",
                        (root, source, clip, row[0]))
            con.commit()
            return None
        h = content_hash(p)
        if reusable and h == row[3]:
            if row[4] == "missing":
                stats["restored"] += 1
            con.execute("UPDATE files SET size=?, mtime=?, state='done', missing_since=NULL, root=?, source=?, clip=? "
                        "WHERE id=?", (st.st_size, st.st_mtime, root, source, clip, row[0]))
            con.commit()
            return None
        if not row and not a.force:     # a move: same content as a file that left its old path
            gone = [fid for fid, (_, vh) in vanished.items() if vh == h]
            old = gone[0] if gone else (con.execute(
                "SELECT id FROM files WHERE state='missing' AND hash=? AND size=? LIMIT 1", (h, st.st_size)).fetchone()
                or [None])[0]
            if old is not None:
                vanished.pop(old, None)
                con.execute("UPDATE files SET moved_from=path, path=?, clip=?, root=?, source=?, mtime=?, state='done', "
                            "missing_since=NULL WHERE id=?", (str(p), clip, root, source, st.st_mtime, old))
                con.commit()
                stats["moved"] += 1
                return None
        kind = "video" if p.suffix.lower() in VIDEO_EXT else "photo"
        if row:
            fid = row[0]
            drop_frames(con, fid, thumbs)
            con.execute("UPDATE files SET clip=?, kind=?, size=?, mtime=?, hash=?, root=?, source=?, state='pending', "
                        "error=NULL, missing_since=NULL WHERE id=?",
                        (clip, kind, st.st_size, st.st_mtime, h, root, source, fid))
        else:
            fid = con.execute("INSERT INTO files(path, clip, kind, size, mtime, hash, root, source) VALUES(?,?,?,?,?,?,?,?)",
                              (str(p), clip, kind, st.st_size, st.st_mtime, h, root, source)).lastrowid
        con.commit()
        shutil.rmtree(thumbs / str(fid), ignore_errors=True)
        return fid

    def finish(fid, error=None):
        con.execute("UPDATE files SET state=?, error=?, indexed=? WHERE id=?",
                    ("error" if error else "done", error, now(), fid))
        con.commit()
        stats["errors" if error else "indexed"] += 1
        if error:
            print(f"error: {error}", file=sys.stderr)

    def flush_photos():
        if not pending_photos:
            return
        batch = [(str(fid), str(p), str(thumbs / str(fid) / "000000000.jpg")) for fid, p in pending_photos]
        for fid, _ in pending_photos:
            (thumbs / str(fid)).mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            recs = analyse(helper, batch, a)
        except RuntimeError as e:
            for fid, _ in pending_photos:
                finish(fid, str(e))
            pending_photos.clear()
            return
        for key, _, th in batch:
            rec = recs.get(key) or {"error": "no result"}
            if rec.get("error"):
                finish(int(key), rec["error"])
                continue
            store_frame(con, int(key), 0.0, th, rec)
            stats["frames"] += 1
            finish(int(key))
        pending_photos.clear()

    done_files = 0
    for n, (p, clip, root, source) in enumerate(todo, 1):
        if a.limit and done_files >= a.limit:
            break
        try:
            fid = prepare(p, clip, root, source)
        except OSError as e:
            print(f"skipped {p}: {e}", file=sys.stderr)
            continue
        if fid is None:
            stats["unchanged"] += 1
            continue
        done_files += 1
        print(f"[{n}/{len(todo)}] {p.name}", file=sys.stderr)
        if p.suffix.lower() in PHOTO_EXT:
            pending_photos.append((fid, p))
            if len(pending_photos) >= PHOTO_BATCH:
                flush_photos()
            continue
        try:
            dur = probe_duration(p)
            con.execute("UPDATE files SET duration=? WHERE id=?", (dur, fid))
            frames = keyframes(p, thumbs / str(fid), a.max_frames, a.scene, dur)
            recs = analyse(helper, [(f"{fid}:{i}", str(f), "") for i, (_, f) in enumerate(frames)], a)
            last = None
            for i, (t, f) in enumerate(frames):
                rec = recs.get(f"{fid}:{i}")
                fp = vec(base64.b64decode(rec["fp"])) if rec and rec.get("fp") else None
                if not rec or rec.get("error") or (fp and last and distance(fp, last) < DUP_DISTANCE):
                    f.unlink(missing_ok=True)          # unreadable, or a near-duplicate of the previous kept frame
                    continue
                store_frame(con, fid, t, f, rec)
                stats["frames"] += 1
                last = fp or last
            finish(fid)
        except RuntimeError as e:
            finish(fid, str(e))
    flush_photos()
    if not (a.limit and done_files >= a.limit):       # a partial run cannot tell a move it has not reached yet
        for fid in vanished:
            con.execute("UPDATE files SET state='missing', missing_since=? WHERE id=?", (now(), fid))
            stats["missing"] += 1
    con.execute("INSERT OR REPLACE INTO meta VALUES('last_index', ?)", (json.dumps(dict(stats, at=time.time())),))
    con.commit()
    private_files(idx)
    print(json.dumps(dict(stats, index=str(idx))))
    return 1 if stats["errors"] else 0


# ---------------------------------------------------------------- query
def stem(w):
    w = w.lower()
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and re.search(r"(s|x|ch|sh)es$", w):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        return w[:-1]
    return w


def expand(text, vocab):
    """[(concept, {label: (weight, how)})]: the labels each query word (or adjacent pair) maps onto, in order."""
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]
    vset = set(vocab)
    parts = {lab: [stem(x) for x in lab.split("_")] for lab in vocab}
    pairs, used = {}, set()
    for i in range(len(words) - 1):          # "blue sky" -> blue_sky, "sail boat" -> sailboat
        for cand in (f"{words[i]}_{words[i + 1]}", f"{words[i]}{words[i + 1]}"):
            if cand in vset and i not in used:
                pairs[i] = (f"{words[i]} {words[i + 1]}", {cand: (W_EXACT, "exact")})
                used |= {i, i + 1}
                break
    terms = []
    for i, w in enumerate(words):
        if i in pairs:
            terms.append(pairs[i])
        if i in used:
            continue
        s, m = stem(w), {}
        for lab in vocab:
            if lab in (w, s):
                m[lab] = (W_EXACT, "exact")
            elif s in parts[lab]:
                m.setdefault(lab, (W_PART, "word in label"))
            elif len(s) >= 4 and "_" not in lab and lab.endswith(s) and lab != s:
                m.setdefault(lab, (W_COMPOUND, "compound"))
        for syn in SYNONYMS.get(w, []) + (SYNONYMS.get(s, []) if s != w else []):
            if syn in vset and syn not in m:
                m[syn] = (W_SYNONYM, f"synonym of {s}")
        if not any(t == w for t, _ in terms):
            terms.append((w, m))
    return terms


def frame_rows(con, source=None):
    q = ("SELECT fr.id, f.clip, f.path, f.source, fr.t, fr.thumb, fr.faces, fr.text FROM frames fr "
         "JOIN files f ON f.id=fr.file_id WHERE f.state='done'" + (" AND f.source=?" if source else ""))
    return {r[0]: dict(frame=r[0], clip=r[1], path=r[2], source=r[3], t=r[4], thumb=r[5], faces=r[6], text=r[7])
            for r in con.execute(q, (source,) if source else ())}


def search(con, text, min_conf=0.03, frames_only=False, top=10, source=None, visible_text=None):
    """(concepts, unmatched words, ranked results). Each concept weighs 1 + ln((N+1)/(df+1)) (N frames, df frames
    matching it), so a rare concept outranks a common one; frames matching every concept come first."""
    vocab = vocabulary(con)
    terms = expand(text, vocab)
    meta = frame_rows(con, source)
    if visible_text:
        phrase = " ".join(visible_text.casefold().split())
        meta = {fid: row for fid, row in meta.items()
                if phrase in " ".join((row["text"] or "").casefold().split())}
    concepts = [(t, labs) for t, labs in terms if labs]
    unmatched = [t for t, labs in terms if not labs]
    hits, df = {}, []
    for ci, (term, labs) in enumerate(concepts):
        qs = ",".join("?" * len(labs))
        matched_frames = set()
        for fid, lab, conf in con.execute(f"SELECT frame_id, label, conf FROM labels WHERE label IN ({qs}) AND conf>=?",
                                          (*labs, min_conf)):
            if fid not in meta:
                continue
            matched_frames.add(fid)
            w, how = labs[lab]
            h = hits.setdefault(fid, {})
            best = h.get(ci)
            if best is None or conf * w > best["score"]:
                h[ci] = dict(term=term, label=lab, conf=round(conf, 4), weight=w, how=how, score=conf * w)
        df.append(len(matched_frames))
    n = len(meta)
    cw = [1 + math.log((n + 1) / (d + 1)) for d in df]
    total = sum(cw) or 1
    ranked = []
    for fid, by_c in hits.items():
        matched = list(by_c.values())
        cov = sum(cw[ci] for ci in by_c) / total
        ranked.append(dict(meta[fid], match="all" if len(by_c) == len(concepts) else "partial",
                           concepts_matched=len(by_c), concepts=len(concepts), coverage=round(cov, 3),
                           score=round(sum(m["score"] for m in matched), 4),
                           matched=sorted(matched, key=lambda m: -m["score"])))
    ranked.sort(key=lambda r: (r["match"] != "all", -r["coverage"], -r["score"], r["clip"], r["t"]))
    if not frames_only:
        best, out = set(), []
        for r in ranked:
            if r["path"] not in best:
                best.add(r["path"])
                out.append(r)
        ranked = out
    return concepts, unmatched, ranked[:top]


def fmt_t(t):
    return f"{int(t // 60)}:{t % 60:04.1f}"


def cmd_query(a):
    con = open_db(index_dir(a))
    concepts, unmatched, res = search(con, a.text, a.min_conf, a.frames, a.top, a.source, a.visible_text)
    if a.json:
        print(json.dumps(dict(query=a.text, concepts=[c for c, _ in concepts], unmatched_words=unmatched,
                              fallback=FALLBACK if unmatched else None,
                              all_concepts_matched=any(r["match"] == "all" for r in res), results=res), indent=1))
        return 0
    for w in unmatched:
        print(f"'{w}': {FALLBACK}")
    if not res:
        print("no frames matched" + (" any searchable word" if concepts else ": no word had a Vision label"))
    elif len(concepts) > 1 and not any(r["match"] == "all" for r in res):
        print(f"no frame matched all {len(concepts)} concepts; partial matches (OR) follow")
    for r in res:
        why = ", ".join(f"{m['label']} {m['conf']:.2f}" for m in r["matched"])
        print(f"{r['score']:.3f}  {r['concepts_matched']}/{r['concepts']}  [{r['source']}] {r['clip']} @ {fmt_t(r['t'])}"
              f"  [{why}]  frame {r['frame']}  {r['thumb']}")
    return 0


def cmd_explain(a):
    con = open_db(index_dir(a))
    concepts, unmatched, res = search(con, a.text, a.min_conf, True, 10_000)
    terms = expand(a.text, vocabulary(con))
    out = dict(query=a.text,
               terms=[dict(word=t, labels={k: dict(weight=v[0], how=v[1]) for k, v in labs.items()},
                           searched=bool(labs), note=None if labs else FALLBACK) for t, labs in terms])
    if a.frame:
        fid = resolve_frame(con, a.frame)
        out["frame"] = next((r for r in res if r["frame"] == fid), dict(frame_rows(con).get(fid, dict(frame=fid)),
                                                                         matched=[]))
        out["frame_labels"] = [dict(label=lab, conf=round(c, 4)) for lab, c in con.execute(
            "SELECT label, conf FROM labels WHERE frame_id=? ORDER BY conf DESC LIMIT 25", (fid,))]
    else:
        out["top"] = res[:5]
    if a.json:
        print(json.dumps(out, indent=1))
        return 0
    for t in out["terms"]:
        labs = ", ".join(f"{k} ({v['how']}, x{v['weight']})" for k, v in t["labels"].items()) or t["note"]
        print(f"'{t['word']}' -> {labs}")
    shown = [out["frame"]] if a.frame else out["top"]
    for r in shown:
        print(f"\nframe {r['frame']} {r.get('clip', '')} @ {fmt_t(r.get('t', 0))} "
              f"({r.get('concepts_matched', 0)}/{len(concepts)} concepts): "
              + ("; ".join(f"'{m['term']}' via {m['label']} {m['conf']:.2f} x{m['weight']}" for m in r["matched"])
                 or "matched nothing"))
    if a.frame:
        print("its strongest labels: " + ", ".join(f"{x['label']} {x['conf']:.2f}" for x in out["frame_labels"]))
    return 0


# ---------------------------------------------------------------- similarity and duplicates
def vec(blob):
    v = array.array("f")
    v.frombytes(blob)
    return v


def distance(a, b):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def within(a, b, limit):
    """Distance if under limit, else None; stops early once the partial sum exceeds it (a lower bound)."""
    lim2, s, n = limit * limit, 0.0, len(a)
    for i in range(0, n, 64):
        s += sum((x - y) ** 2 for x, y in zip(a[i:i + 64], b[i:i + 64]))
        if s >= lim2:
            return None
    return math.sqrt(s)


def resolve_frame(con, ref):
    if re.fullmatch(r"\d+", str(ref)):
        if con.execute("SELECT 1 FROM frames WHERE id=?", (int(ref),)).fetchone():
            return int(ref)
        sys.exit(f"no frame {ref} in the index")
    m = re.fullmatch(r"(.+)@([0-9.]+)", str(ref))
    if m:
        row = con.execute("SELECT fr.id FROM frames fr JOIN files f ON f.id=fr.file_id WHERE f.clip=? OR f.path=? "
                          "ORDER BY abs(fr.t-?) LIMIT 1", (m.group(1), m.group(1), float(m.group(2)))).fetchone()
        if row:
            return row[0]
    sys.exit(f"no frame matches {ref!r} (give a frame id, CLIP@SECONDS, or an image file)")


def cmd_similar(a):
    con = open_db(index_dir(a))
    src = Path(a.frame).expanduser()
    if src.is_file():
        rec = analyse(helper_cmd(a), [("q", str(src.resolve()), "")], argparse.Namespace(ocr=False, faces=False)).get("q")
        if not rec or not rec.get("fp"):
            sys.exit(f"no feature print for {src}: {rec and rec.get('error')}")
        q, exclude = vec(base64.b64decode(rec["fp"])), None
    else:
        exclude = resolve_frame(con, a.frame)
        q = vec(con.execute("SELECT fp FROM frames WHERE id=?", (exclude,)).fetchone()[0])
    meta = frame_rows(con)
    res = []
    for fid, blob in con.execute("SELECT id, fp FROM frames WHERE fp IS NOT NULL"):
        if fid == exclude or fid not in meta:
            continue
        v = vec(blob)
        if len(v) != len(q):
            continue
        res.append(dict(meta[fid], distance=round(distance(q, v), 4)))
    res.sort(key=lambda r: r["distance"])
    res = res[:a.top]
    if a.json:
        print(json.dumps(dict(frame=str(a.frame), results=res), indent=1))
        return 0
    for r in res:
        print(f"{r['distance']:.3f}  [{r['source']}] {r['clip']} @ {fmt_t(r['t'])}  frame {r['frame']}  {r['thumb']}")
    return 0


def duplicates(con, threshold=NEAR_DUP_DISTANCE):
    """Exact groups (same SHA-256) and near groups (any frame pair of two files within threshold), indexed files
    present on disk only. Pure Python, pairwise: fine for thousands of frames, slow for hundreds of thousands."""
    files = {r[0]: dict(id=r[0], path=r[1], clip=r[2], source=r[3], hash=r[4]) for r in con.execute(
        "SELECT id, path, clip, source, hash FROM files WHERE state='done'")}
    by_hash = {}
    for f in files.values():
        by_hash.setdefault(f["hash"], []).append(f["id"])
    exact = [sorted(ids) for ids in by_hash.values() if len(ids) > 1]
    rep = {fid: ids[0] for ids in exact for fid in ids}       # an exact group is one item for near-duplicates
    frames = [(rep.get(fid, fid), vec(fp)) for fid, fp in con.execute(
        "SELECT file_id, fp FROM frames WHERE fp IS NOT NULL ORDER BY file_id, t") if fid in files]
    parent, best = {}, {}

    def find(x):
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    for i in range(len(frames)):
        fi, vi = frames[i]
        for j in range(i + 1, len(frames)):
            fj, vj = frames[j]
            if fi == fj or len(vi) != len(vj):
                continue
            d = within(vi, vj, threshold)
            if d is not None:
                ri, rj = find(fi), find(fj)
                if ri != rj:
                    parent[rj] = ri
                key = tuple(sorted((fi, fj)))
                best[key] = min(d, best.get(key, d))
    groups = {}
    for x in {f for pair in best for f in pair}:
        groups.setdefault(find(x), set()).add(x)
    near = []
    for members in groups.values():
        ids = sorted({fid for m in members for fid in ([m] + [k for k, v in rep.items() if v == m and k != m])})
        dists = [v for k, v in best.items() if k[0] in members and k[1] in members]
        near.append(dict(files=ids, max_pair_distance=round(max(dists), 4)))
    show = lambda ids: [dict((k, files[i][k]) for k in ("id", "source", "clip", "path")) for i in ids]  # noqa: E731
    return dict(threshold=threshold,
                exact=[dict(kind="exact", hash=files[g[0]]["hash"], files=show(g)) for g in sorted(exact)],
                near=[dict(kind="near", max_pair_distance=g["max_pair_distance"], files=show(g["files"]))
                      for g in sorted(near, key=lambda g: g["files"])])


def cmd_dupes(a):
    con = open_db(index_dir(a))
    d = duplicates(con, a.threshold)
    if a.json:
        print(json.dumps(d, indent=1))
        return 0
    print(f"{len(d['exact'])} exact group(s) (same SHA-256), {len(d['near'])} near group(s) (feature-print distance "
          f"< {d['threshold']}). Nothing is deleted; the director decides.")
    for g in d["exact"] + d["near"]:
        head = "exact" if g["kind"] == "exact" else f"near (<= {g['max_pair_distance']})"
        print(f"\n{head}:")
        for f in g["files"]:
            print(f"  [{f['source']}] {f['path']}")
    return 0


def cmd_labels(a):
    d = index_dir(a)
    if (d / "visual_index.sqlite").is_file():
        vocab = vocabulary(open_db(d), None) or vocabulary(open_db(d), helper_cmd(a))
    else:
        r = subprocess.run(helper_cmd(a) + ["labels"], capture_output=True, text=True)
        vocab = json.loads(r.stdout or "[]")
    if a.grep:
        vocab = [v for v in vocab if a.grep.lower() in v]
    print("\n".join(vocab))
    return 0


def cmd_status(a):
    d = index_dir(a)
    con = open_db(d)
    states = dict(con.execute("SELECT state, count(*) FROM files GROUP BY state").fetchall())
    sources = dict(con.execute("SELECT COALESCE(source, '?'), count(*) FROM files WHERE state='done' GROUP BY source"))
    print(json.dumps(dict(index=str(d), files=states, sources=sources,
                          frames=con.execute("SELECT count(*) FROM frames").fetchone()[0],
                          vocabulary=len(vocabulary(con)),
                          missing=[dict(path=p, since=s) for p, s in con.execute(
                              "SELECT path, missing_since FROM files WHERE state='missing' LIMIT 20")],
                          errors=[dict(path=p, error=e) for p, e in con.execute(
                              "SELECT path, error FROM files WHERE state='error' LIMIT 20")]), indent=1))
    return 0


def main(argv=None):
    os.umask(0o077)            # thumbnails, temporary frames and the index are owner-only
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--library", action="store_true",
                       help="the persistent library index in the data home (<data home>/visual-library)")
        p.add_argument("--index", help="index folder (default <project>/.film-editor/visual-index)")
        p.add_argument("--project", help="production root for the default index (default: current folder)")
        p.add_argument("--catalog", help="a media_catalog.py catalogue; the index sits beside its .film-editor/")
        p.add_argument("--helper", help="analysis helper executable (default: compile scripts/visual_index.swift)")
        return p

    p = common(sub.add_parser("index", help="index videos and photographs (files or folders)"))
    p.add_argument("paths", nargs="*")
    p.add_argument("--max-frames", type=int, default=12, help="keyframes per video (default 12)")
    p.add_argument("--scene", type=float, default=0.3, help="ffmpeg scene-change threshold 0-1 (default 0.3)")
    p.add_argument("--ocr", action="store_true", help="also store recognised text")
    p.add_argument("--faces", action="store_true", help="also store a face count")
    p.add_argument("--limit", type=int, help="analyse at most N new or changed files this run")
    p.add_argument("--force", action="store_true", help="re-analyse unchanged files")
    for name in ("query", "explain"):
        p = common(sub.add_parser(name))
        p.add_argument("text")
        p.add_argument("--min-conf", type=float, default=0.03, help="ignore label confidences below this (0.03)")
        p.add_argument("--json", action="store_true")
        if name == "query":
            p.add_argument("--top", type=int, default=10)
            p.add_argument("--frames", action="store_true", help="every matching frame, not the best per clip")
            p.add_argument("--source", help="only this production or folder (as shown in results)")
            p.add_argument("--visible-text", help="require a phrase in OCR text already recorded for the frame")
        else:
            p.add_argument("--frame", help="explain one frame (id or CLIP@SECONDS)")
    p = common(sub.add_parser("similar", help="frames that look most like FRAME"))
    p.add_argument("frame")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p = common(sub.add_parser("dupes", help="exact and near-duplicate groups; never deletes"))
    p.add_argument("--threshold", type=float, default=NEAR_DUP_DISTANCE,
                   help="feature-print distance for near-duplicates (default 0.5; see NEAR_DUP_DISTANCE)")
    p.add_argument("--json", action="store_true")
    p = common(sub.add_parser("labels", help="the Vision label vocabulary"))
    p.add_argument("--grep")
    common(sub.add_parser("status"))
    a = ap.parse_args(argv)
    if a.cmd == "index" and not a.paths and not a.catalog:
        ap.error("index needs PATH... or --catalog")
    return dict(index=cmd_index, query=cmd_query, explain=cmd_explain, similar=cmd_similar, dupes=cmd_dupes,
                labels=cmd_labels, status=cmd_status)[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
