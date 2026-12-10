#!/usr/bin/env python3
"""Media-intelligence tests on synthetic fixtures only: catalogue, Apple Photos discovery and fetch through a fake
photos_kit (and a fake osxphotos), the shared Photos and whisper modules, boundaries, triage, transcription,
adaptive sampling, contact sheets and the status page. Standard library only.

Every file is generated in a temporary folder and deleted afterwards; FILM_EDITOR_HOME is a temporary folder.
ffmpeg (test patterns) and Swift on macOS are used when present; the parts that need them are skipped otherwise.
No real osxphotos, whisper model, Photos library, iCloud download, network or real media is touched: the
compiled photos_kit is only ever asked for usage errors and refusals, which it answers before any Photos call.

    python3 tests/test_media_intelligence.py            # all cases
    python3 tests/test_media_intelligence.py -k boundaries
"""
import hashlib
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import stat
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TEMPLATE = ROOT / "assets" / "templates" / "production-config.example.json"
CASES = []
HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
HAVE_SWIFT = sys.platform == "darwin" and bool(shutil.which("swiftc"))
sys.path.insert(0, str(ROOT / "tests"))
from fe_testkit import ModuleEnv  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="fe-media-intel-")).resolve()
FAKE_KIT = WORK / "fake_photos_kit.py"
FAKE_OSX = WORK / "fake_osxphotos.py"
ENV = ModuleEnv.temp_home(prefix="fe-media-intel-home-", FILM_EDITOR_STORAGE_POLICY=str(WORK / "storage-policy.json"),
                          SPLICE87_PHOTOKIT=str(FAKE_KIT), SPLICE87_PHOTOS_LIBRARY=str(WORK / "Library.photoslibrary"),
                          FAKE_PHOTOS_LIB=str(WORK / "library.json"), FAKE_PHOTOS_LOG=str(WORK / "calls.log"),
                          FILM_EDITOR_OSXPHOTOS=str(WORK / "no-osxphotos"), FILM_EDITOR_WHISPER_MODEL=None,
                          FILM_EDITOR_WHISPER_VAD_MODEL=None, FILM_EDITOR_WHISPER_CLI=None)


def case(fn):
    CASES.append(fn)
    return fn


class Skip(Exception):
    pass


def run(script, *args, env=None):
    p = subprocess.run([sys.executable, "-I", str(SCRIPTS / script), *map(str, args)], capture_output=True, text=True,
                       env={**os.environ, **(env or {})}, timeout=300)
    return p.returncode, p.stdout + p.stderr


def ok(script, *args, env=None):
    rc, out = run(script, *args, env=env)
    assert rc == 0, f"{script} {' '.join(map(str, args))} failed:\n{out[-1500:]}"
    return out


def last_json(out):
    return json.loads([line for line in out.splitlines() if line.startswith("{")][-1])


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(SCRIPTS))
    return mod


def noon(y, m, d):
    return time.mktime((y, m, d, 12, 0, 0, 0, 0, -1))


# Synthetic footage: (file, capture date). Codes follow capture order: V0001..V0007, P0001.
CLIPS = [("a_previous_party.mp4", (2031, 2, 20)), ("b_party_leftovers.mp4", (2031, 4, 10)),
         ("c_garden.mp4", (2031, 4, 12)), ("d_kitchen.mp4", (2031, 6, 5)), ("e_sibling_dance.mp4", (2031, 6, 7)),
         ("f_harbour.mp4", (2031, 9, 1)), ("g_after_window.mp4", (2032, 3, 10))]
PHOTO = ("h_portrait.jpg", (2031, 4, 15))


def make_media(path, kind):
    if HAVE_FFMPEG and kind == "video":
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=30:duration=1",
               "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(path)]
    elif HAVE_FFMPEG:
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "smptebars=size=120x160", "-frames:v", "1", str(path)]
    else:
        path.write_bytes(os.urandom(2048))         # discovery only stats files
        return
    p = subprocess.run(cmd, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr


_MASTER = {}


def project(t):
    """A copy of the synthetic project in t: (root, footage, catalogue path)."""
    if "dir" not in _MASTER:
        _MASTER["tmp"] = tempfile.TemporaryDirectory()
        src = Path(_MASTER["tmp"].name) / "Example Film"
        foot = src / "01 - Footage"
        foot.mkdir(parents=True)
        (src / "CLAUDE.md").write_text("# synthetic test film\n")
        for name, date in CLIPS + [PHOTO]:
            make_media(foot / name, "photo" if name.endswith(".jpg") else "video")
            os.utime(foot / name, (noon(*date), noon(*date)))
        (foot / ".hidden.mp4").write_bytes(b"x")    # dot files are never catalogued
        (foot / "notes.txt").write_text("not media")
        _MASTER["dir"] = src
    root = Path(t) / "Example Film"
    shutil.copytree(_MASTER["dir"], root, copy_function=shutil.copy2)
    return root, root / "01 - Footage", root / ".film-editor" / "catalog" / "catalog.sqlite"


def digest(folder):
    h = hashlib.sha256()
    for p in sorted(folder.rglob("*")):
        st = p.stat()
        h.update(f"{p.relative_to(folder)}|{st.st_size}|{st.st_mtime_ns}".encode())
        if p.is_file():
            h.update(p.read_bytes())
    return h.hexdigest()


def q(cat, sql, *args):
    con = sqlite3.connect(cat)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def config(t):
    cfg = json.loads(TEMPLATE.read_text())
    path = Path(t) / "production-config.json"
    path.write_text(json.dumps(cfg))
    return path, cfg


NOTES = [  # poster-triage notes, one list per sheet
    {"code": "V0002", "alex": "unclear", "others": [], "potential": 5, "categories": ["party"], "fetch": "must"},
    {"code": "V0003", "alex": "yes", "others": [], "potential": 4, "categories": ["everyday"], "fetch": "must",
     "description": "plays in the garden"},
    {"code": "V0004", "alex": "yes", "others": ["Sam"], "potential": 3, "categories": ["home"], "fetch": "should"},
    {"code": "V0005", "alex": "no", "others": ["Sam"], "potential": 1, "categories": [], "fetch": "maybe", "sensitive": True},
    {"code": "V0006", "alex": "no", "others": [], "potential": 2, "categories": ["travel"], "fetch": "should"},
    {"code": "V0007", "alex": "likely", "others": [], "potential": 2, "categories": [], "fetch": "maybe"},
    {"code": "V9999", "alex": "yes", "others": [], "potential": 5, "categories": [], "fetch": "must"},
]


def triaged(t):
    """Project with a catalogue, codes, triage notes merged and boundaries applied."""
    root, foot, cat = project(t)
    ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
    ok("triage_sheets.py", cat, root / ".film-editor" / "analysis" / "triage")      # assigns codes; no posters yet
    ok("triage_sheets.py", cat, root / ".film-editor" / "analysis" / "triage", "--kind", "photo")
    notes = root / ".film-editor" / "analysis" / "triage-notes"
    notes.mkdir(parents=True)
    (notes / "sheet_001.json").write_text(json.dumps(NOTES))
    cfg_path, cfg = config(t)
    return root, foot, cat, notes, cfg_path, cfg


def codes(cat):
    return {c: (aid, rest) for c, aid, *rest in q(cat, "SELECT code, id, subject_role, role_basis, priority, in_window, "
                                                       "excluded, privacy FROM assets WHERE code IS NOT NULL")}


# ---------------------------------------------------------------- catalogue

@case
def catalog_fs_discovery_is_idempotent_and_detects_changes():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat = project(t)
        r1 = last_json(ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot))
        assert (r1["new"], r1["already"], r1["changed"]) == (8, 0, 0), r1
        ids1 = {r[0] for r in q(cat, "SELECT id FROM assets")}
        assert all(i.startswith("fs:") for i in ids1) and len(ids1) == 8
        r2 = last_json(ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot))
        assert (r2["new"], r2["already"], r2["changed"]) == (0, 8, 0), r2
        assert {r[0] for r in q(cat, "SELECT id FROM assets")} == ids1, "rediscovery must not duplicate or re-key"
        kinds = dict(q(cat, "SELECT kind, count(*) FROM assets GROUP BY kind"))
        assert kinds == {"video": 7, "photo": 1}, kinds
        victim = foot / CLIPS[-1][0]                 # an edit: new size, same mtime
        st = victim.stat()
        with open(victim, "ab") as f:
            f.write(b"\0" * 16)
        os.utime(victim, ns=(st.st_atime_ns, st.st_mtime_ns))
        r3 = last_json(ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot))
        assert (r3["new"], r3["changed"]) == (0, 1), r3
        changed = q(cat, "SELECT original_filename, probe_state, transcribe_state FROM assets WHERE changed=1")
        assert changed == [(victim.name, "pending", "pending")], changed
        assert q(cat, "SELECT count(*) FROM runs WHERE cmd='discover'")[0][0] == 3


@case
def catalog_probe_and_posters_stay_outside_the_footage():
    if not HAVE_FFMPEG:
        raise Skip("ffmpeg/ffprobe not on PATH")
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat = project(t)
        before = digest(foot)
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        r = last_json(ok("media_catalog.py", "probe", cat))
        assert r["probed"] == 7, r
        rows = q(cat, "SELECT orientation, audio, hdr, round(duration), json_extract(meta,'$.duration') IS NOT NULL "
                      "FROM assets WHERE kind='video'")
        assert set(rows) == {("landscape", 1, "SDR", 1.0, 1)}, rows
        rc, out = run("media_catalog.py", "posters", cat, "--dest", foot / "posters")
        assert rc != 0 and "REFUSING" in out and not (foot / "posters").exists(), out
        dest = root / ".film-editor" / "posters"
        r = last_json(ok("media_catalog.py", "posters", cat, "--dest", dest))
        assert r["posters"] == 8, r
        assert len(list(dest.glob("*.jpg"))) == 7     # the photo is its own poster, read in place
        assert q(cat, "SELECT count(*) FROM assets WHERE poster IS NULL")[0][0] == 0
        status = json.loads(ok("media_catalog.py", "status", cat))
        assert ["landscape", 7, 0.1] in status["orientation"], status["orientation"]
        assert digest(foot) == before, "originals must stay untouched"


@case
def catalog_separates_decode_from_probe_and_reuses_unchanged_samples():
    if not HAVE_FFMPEG:
        raise Skip("ffmpeg/ffprobe not on PATH")
    with tempfile.TemporaryDirectory() as t:
        _, foot, cat = project(t)
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        ok("media_catalog.py", "probe", cat)
        assert q(cat, "SELECT decode_state FROM assets WHERE probe_state='done' LIMIT 1") == [("pending",)]
        first = last_json(ok("media_catalog.py", "decode", cat))
        assert (first["sampled"], first["errors"]) == (8, 0), first
        second = last_json(ok("media_catalog.py", "decode", cat))
        assert second["reused"] == 8, second
        victim = foot / CLIPS[0][0]
        victim.write_bytes(b"not a movie")
        rc, output = run("media_catalog.py", "decode", cat)
        assert rc == 1 and last_json(output)["errors"] == 1, output


@case
def catalog_indexes_acoustic_samples_only_for_the_recorded_bytes():
    if not HAVE_FFMPEG:
        raise Skip("ffmpeg/ffprobe not on PATH")
    with tempfile.TemporaryDirectory() as t:
        _, foot, cat = project(t)
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        ok("media_catalog.py", "probe", cat)
        clip = foot / CLIPS[0][0]
        aid, = q(cat, "SELECT id FROM assets WHERE original_filename=?", clip.name)[0]
        sha = hashlib.sha256(clip.read_bytes()).hexdigest()
        events = Path(t) / "events.jsonl"
        events.write_text(json.dumps({"clip": aid, "media_sha256": sha, "events": [{"t": 0.1, "c": {"laughter": 0.8}}]}) + "\n")
        for _ in range(2):
            ok("media_catalog.py", "sound", cat, "--asset", aid, "--sha256", sha, "--events", events)
        assert q(cat, "SELECT kind,text,conf FROM segments") == [("sound", "laughter", 0.8)]
        same = clip.stat()
        clip.write_bytes(b"x" * same.st_size)
        os.utime(clip, ns=(same.st_atime_ns, same.st_mtime_ns))
        rc, output = run("media_catalog.py", "sound", cat, "--asset", aid, "--sha256", sha, "--events", events)
        assert rc != 0 and "differ" in output, output
        replacement = hashlib.sha256(clip.read_bytes()).hexdigest()
        rc, output = run("media_catalog.py", "sound", cat, "--asset", aid, "--sha256", replacement, "--events", events)
        assert rc != 0 and "do not record" in output, output
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        assert q(cat, "SELECT kind FROM segments") == []


@case
def catalog_missing_optional_tools_are_reported_cleanly():
    with tempfile.TemporaryDirectory() as t:
        empty = Path(t) / "bin"
        empty.mkdir()
        cat = Path(t) / "c.sqlite"
        bare = {"PATH": str(empty), "SPLICE87_PHOTOKIT": "", "FILM_EDITOR_OSXPHOTOS": ""}
        rc, out = run("media_catalog.py", "discover", cat, "--source", "photos", env=bare)
        assert rc != 0 and "missing dependency: Apple Photos discovery needs the PhotoKit helper" in out \
            and "uv tool install osxphotos" in out and "Traceback" not in out, out
        rc, out = run("media_catalog.py", "discover", cat, "--source", "photos", "--via", "osxphotos", env=bare)
        assert rc != 0 and "missing dependency: osxphotos" in out and "Traceback" not in out, out
        rc, out = run("media_catalog.py", "discover", cat, "--source", "photos", "--via", "index", env=bare)
        assert rc != 0 and "missing dependency: swiftc" in out and "Traceback" not in out, out
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", Path(t) / "m", env=bare)
        assert rc == 0 and last_json(out)["to_fetch"] == 0, out     # nothing selected: no tool needed
        rc, out = run("media_catalog.py", "probe", cat, env={"PATH": str(empty)})
        assert rc != 0 and "missing dependency: ffprobe" in out and "Traceback" not in out, out
        rc, out = run("transcribe.py", cat, Path(t) / "tr", env={"PATH": str(empty)})
        assert rc != 0 and "missing dependency: whisper-cli" in out and "Traceback" not in out, out
        fake = Path(t) / "fake"
        fake.mkdir()
        for tool in ("whisper-cli", "ffmpeg"):
            (fake / tool).write_text("#!/bin/sh\nexit 0\n")
            (fake / tool).chmod(0o755)
        rc, out = run("transcribe.py", cat, Path(t) / "tr", env={"PATH": str(fake), "FILM_EDITOR_HOME": str(Path(t) / "fe")})
        assert rc != 0 and "missing dependency: model" in out and str(Path(t) / "fe" / "models") in out, out
        assert not (Path(t) / "tr").exists()
        rc, out = run("media_catalog.py", "init", ROOT / "catalog.sqlite")
        assert rc != 0 and "inside the skill repository" in out and not (ROOT / "catalog.sqlite").exists(), out


@case
def catalog_privacy_holds_manual_and_released():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat, notes, cfg_path, cfg = triaged(t)
        con = sqlite3.connect(cat)
        con.execute("UPDATE assets SET ai_caption='a birthday cake on a table' WHERE code IN ('V0002','V0003')")
        con.commit(); con.close()
        r = last_json(ok("media_catalog.py", "privacy", cat, "--hold-words", "cake"))
        assert r["held"] == 2, r
        ok("media_catalog.py", "privacy", cat, "--hold", "V0004", "--reason", "director: private moment")
        ok("media_catalog.py", "privacy", cat, "--release", "V0003", "--reason", "director 2031-05-02")
        r = last_json(ok("media_catalog.py", "privacy", cat, "--hold-words", "cake"))   # the rule runs again
        state = dict(q(cat, "SELECT code, privacy FROM assets WHERE code IN ('V0002','V0003','V0004')"))
        assert state == {"V0002": "hold", "V0003": "ok", "V0004": "manual"}, state
        assert r == {"held": 1, "manual": 1}, r


# ---------------------------------------------------------------- triage and boundaries

@case
def triage_sheets_assign_stable_codes():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat = project(t)
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        out = root / ".film-editor" / "analysis" / "triage"
        r = last_json(ok("triage_sheets.py", cat, out))
        assert r == {"sheets": 0, "assets": 0}, r       # no posters: nothing to draw, codes still assigned
        got = dict(q(cat, "SELECT original_filename, code FROM assets WHERE kind='video'"))
        assert got == {name: f"V{i:04d}" for i, (name, _) in enumerate(CLIPS, 1)}, got
        ok("triage_sheets.py", cat, out, "--kind", "photo")
        assert q(cat, "SELECT code FROM assets WHERE kind='photo'") == [("P0001",)]
        ok("triage_sheets.py", cat, out)
        assert dict(q(cat, "SELECT original_filename, code FROM assets WHERE kind='video'")) == got, "codes must not change"


@case
def triage_merge_priority_sensitive_and_idempotent():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat, notes, cfg_path, cfg = triaged(t)
        fetch_list = Path(t) / "fetch.txt"
        r = last_json(ok("triage_merge.py", cat, notes, "--config", cfg_path, "--fetch-list", fetch_list))
        assert r["subject_key"] == "alex" and r["notes"] == 6 and r["unknown_codes"] == 1 and r["sensitive_held"] == 1, r
        pr = {c: v[1][2] for c, v in codes(cat).items() if c.startswith("V")}
        # fetch weight + potential x 0.6 + subject presence (no Photos sound labels, short clips, no favourites)
        assert pr == {"V0001": None, "V0002": 7.3, "V0003": 7.9, "V0004": 5.8, "V0005": 1.6, "V0006": 3.7, "V0007": 3.2}, pr
        c = codes(cat)
        assert c["V0005"][1][5] == "manual", "a sensitive note must hold the asset"
        assert fetch_list.read_text().split() == [c["V0003"][0], c["V0002"][0], c["V0004"][0]]
        ok("triage_merge.py", cat, notes, "--subject-key", "alex")
        assert q(cat, "SELECT count(*) FROM visual WHERE reviewer='poster-triage'")[0][0] == 6, "re-import must replace"
        assert q(cat, "SELECT note FROM visual v JOIN assets a ON a.id=v.asset_id WHERE a.code='V0003'") == [("plays in the garden",)]


@case
def boundaries_window_exclusions_roles_and_set_role_persistence():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat, notes, cfg_path, cfg = triaged(t)
        ok("triage_merge.py", cat, notes, "--config", cfg_path)
        stats = last_json(ok("boundaries.py", "apply", cat, cfg_path))
        assert stats["in_window"] == 6 and stats["out_of_window"] == 2 and stats["excluded"] == 2, stats
        c = codes(cat)
        role = {k: v[1][0] for k, v in c.items() if k.startswith("V")}
        assert role == {"V0001": None, "V0002": "uncertain", "V0003": "primary", "V0004": "interaction",
                        "V0005": "sibling", "V0006": "context", "V0007": "uncertain"}, role
        win = {k: v[1][3] for k, v in c.items()}
        assert win["V0001"] == 0 and win["V0007"] == 0 and win["V0003"] == 1 and win["P0001"] == 1, win
        assert c["V0001"][1][4].startswith("previous-birthday") and c["V0002"][1][4].startswith("previous-birthday")
        assert c["V0003"][1][4] is None
        pr = {k: v[1][2] for k, v in c.items() if k.startswith("V")}
        assert pr == {"V0001": None, "V0002": -9, "V0003": 8.9, "V0004": 6.3, "V0005": -1.4, "V0006": 4.0, "V0007": -9}, pr
        rc, out = run("boundaries.py", "set-role", cat, "V0006", "present", "--basis", "rule:sneaky")
        assert rc != 0, out
        ok("boundaries.py", "set-role", cat, "V0006", "present", "--basis", "director 2031-09-03")
        ok("boundaries.py", "apply", cat, cfg_path)
        ok("boundaries.py", "apply", cat, cfg_path)                 # repeated runs keep the decision
        c = codes(cat)
        assert tuple(c["V0006"][1][:3]) == ("present", "director 2031-09-03", 4.5), c["V0006"]
        assert c["V0003"][1][1] == "rule:poster-triage"
        rc, out = run("boundaries.py", "set-role", cat, "V4242", "present", "--basis", "director")
        assert rc != 0 and '"updated": 0' in out, out


@case
def boundaries_coverage_report():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat, notes, cfg_path, cfg = triaged(t)
        ok("triage_merge.py", cat, notes, "--config", cfg_path)
        ok("boundaries.py", "apply", cat, cfg_path)
        ok("boundaries.py", "set-role", cat, "V0006", "present", "--basis", "director")
        md = root / "editing" / "coverage.md"
        md.parent.mkdir()
        out = ok("boundaries.py", "coverage", cat, cfg_path, "--md", md)
        lines = out.strip().splitlines()
        assert "| Alex-relevant |" in lines[0] and "| Sam-focus |" in lines[0], lines[0]
        months = [ln.split("|")[1].strip() for ln in lines[2:]]
        assert months == ["2031-04", "2031-06", "2031-09"], months   # out-of-window months are left out
        assert lines[2] == "| 2031-04 | 2 | 0 | 1 | 1 | 1 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |", lines[2]
        assert lines[3] == "| 2031-06 | 2 | 0 | 0 | 0 | 1 | 0 | 1 | 2 | 0 | 0 | 0 | 0 | 0 |", lines[3]
        assert lines[4] == "| 2031-09 | 1 | 0 | 0 | 0 | 1 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |", lines[4]
        text = md.read_text()
        assert "Window 2031-03-01 → 2032-03-01" in text and lines[2] in text


@case
def config_template_is_synthetic_and_complete():
    cfg = json.loads(TEMPLATE.read_text())
    for key in ("production", "subject", "window", "exclusions", "subject_roles", "role_weights"):
        assert key in cfg, key
    assert set(cfg["role_weights"]) == set(cfg["subject_roles"]), "every role needs a weight"
    assert cfg["subject"]["not_subject_role"] in cfg["subject_roles"]
    assert cfg["subject"]["name"] == "Alex" and cfg["subject"]["not_subject"][0]["name"] == "Sam"


# ---------------------------------------------------------------- transcription and deep review

WHISPER = {
    "result": {"language": "es"},
    "transcription": [
        {"text": " Hola, ¿qué tal?", "offsets": {"from": 0, "to": 1500},
         "tokens": [{"text": "[_BEG_]", "p": 0.1}, {"text": " Hola", "p": 0.9}, {"text": ",", "p": 0.8},
                    {"text": " qué tal", "p": 0.7}, {"text": "<|endoftext|>", "p": 0.01}]},
        {"text": " mmm sí", "offsets": {"from": 1500, "to": 2100}, "tokens": [{"text": " mmm", "p": 0.3}, {"text": " sí", "p": 0.5}]},
        {"text": "   ", "offsets": {"from": 2100, "to": 2200}, "tokens": []},
        {"text": " Gracias por ver el video", "offsets": {"from": 2200, "to": 4000}, "tokens": [{"text": " Gracias", "p": 0.95}]},
        *[{"text": " otra vez", "offsets": {"from": 4000 + i * 500, "to": 4500 + i * 500}, "tokens": [{"text": " otra vez", "p": 0.9}]}
          for i in range(4)],
        {"text": " ...", "offsets": {"from": 6000, "to": 6500}, "tokens": []},
    ],
}


@case
def transcribe_segments_confidence_flags_and_loops():
    tr = load("transcribe")
    lang, segs = tr.segments_from(WHISPER)
    assert lang == "es"
    assert [s["text"] for s in segs] == ["Hola, ¿qué tal?", "mmm sí", "Gracias por ver el video", "otra vez", "otra vez", "..."]
    first = segs[0]
    assert (first["t0"], first["t1"], first["conf"], first["flags"]) == (0.0, 1.5, 0.8, []), first
    assert segs[1]["conf"] == 0.4 and segs[1]["flags"] == ["uncertain"], segs[1]
    assert "hallucination-pattern" in segs[2]["flags"], segs[2]
    assert segs[3]["flags"] == [] and segs[4]["flags"] == ["repetition"], segs[3:5]
    assert segs[5]["flags"] == ["uncertain", "non-speech"] and segs[5]["conf"] == 0.0, segs[5]
    assert tr.key_of("photos:abc123:1A2B-3C/x") == "1A2B-3C_x"


@case
def deep_sheets_timestamp_chooser():
    ds = load("deep_sheets")
    assert ds.grid(10) == [0.3, 1.8, 3.3, 4.8, 6.3, 7.8, 9.3]
    assert ds.grid(0.1) == [0.05]
    assert ds.grid(30)[:3] == [0.3, 2.8, 5.3] and ds.grid(90)[:3] == [0.3, 5.3, 10.3]
    # shot and dialogue frames are kept; grid frames within 0.7 s of them are dropped; beyond the end is ignored
    assert ds.choose(10, [0.4, 5.4], [2.3, 12.0], 24) == [0.4, 2.3, 3.3, 5.4, 6.3, 7.8, 9.3]
    many = ds.choose(120, [float(s) for s in range(0, 120, 2)], [], 10)
    assert len(many) == 10 and many == sorted(many) and all(0 <= x < 120 for x in many), many
    assert len([x for x in many if x % 2 == 0]) >= 6, "boundary frames take up to 60 % of the budget"
    assert ds.choose(5, [], [], 24) == ds.grid(5)
    with tempfile.TemporaryDirectory() as t:
        clips = Path(t) / "clips"
        clips.mkdir()
        (clips / "k.json").write_text(json.dumps({"file": "sub/c_garden.mp4", "shots": [{"start": 0, "end": 2}, {"start": 2, "end": 5}]}))
        (clips / "bad.json").write_text("{not json")
        assert ds.shots_for(t, "/elsewhere/c_garden.mp4") == [0.4, 2.4]
        assert ds.shots_for(t, "/elsewhere/other.mp4") == [] and ds.shots_for(None, "/x.mp4") == []


@case
def sheets_render_with_privacy_and_cache():
    if not (HAVE_FFMPEG and HAVE_SWIFT):
        raise Skip("ffmpeg and swiftc on macOS needed")
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat, notes, cfg_path, cfg = triaged(t)
        before = digest(foot)
        env = {"FILM_EDITOR_HOME": str(Path(t) / "fe")}
        ok("media_catalog.py", "probe", cat)
        ok("media_catalog.py", "posters", cat, "--dest", root / ".film-editor" / "posters")
        ok("triage_merge.py", cat, notes, "--config", cfg_path)              # V0005 becomes a manual hold
        ok("boundaries.py", "apply", cat, cfg_path)
        tri = root / ".film-editor" / "analysis" / "triage"
        r = last_json(ok("triage_sheets.py", cat, tri, "--per", "3", env=env))
        index = json.loads((tri / "index.json").read_text())
        drawn = [i["code"] for s in index.values() for i in s["items"]]
        assert drawn == ["V0003", "V0004", "V0006"] and r == {"sheets": 1, "assets": 3}, (drawn, r)
        sheet = tri / "sheet_001.jpg"
        assert sheet.read_bytes()[:2] == b"\xff\xd8", "a JPEG sheet"
        assert len(list((Path(t) / "fe" / "cache" / "bin").glob("contact_sheet-*"))) == 1
        m = sheet.stat().st_mtime_ns
        ok("triage_sheets.py", cat, tri, "--per", "3", env=env)
        assert sheet.stat().st_mtime_ns == m, "unchanged sheets are not redrawn"
        deep = root / ".film-editor" / "analysis" / "deep"
        r = last_json(ok("deep_sheets.py", cat, deep, "--max-frames", "6", env=env))
        assert r["clips"] == 3 and r["built"] == r["packs"] >= 1, r
        pack = json.loads(sorted(deep.glob("deep_*.json"))[0].read_text())
        assert pack["clips"][0]["code"] == "V0003" and "path" not in pack["clips"][0]
        r = last_json(ok("deep_sheets.py", cat, deep, "--max-frames", "6", env=env))
        assert r["built"] == 0, "unchanged packs are not rebuilt"
        assert digest(foot) == before, "originals must stay untouched"
        rc, out = run("triage_sheets.py", cat, Path(t) / "other", env={"PATH": str(Path(t) / "nothing")})
        assert rc != 0 and "missing dependency: swiftc" in out and "Traceback" not in out, out


# ---------------------------------------------------------------- status page

@case
def status_page_is_generic_and_local():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat, notes, cfg_path, cfg = triaged(t)
        ok("triage_merge.py", cat, notes, "--config", cfg_path)
        tri = root / ".film-editor" / "analysis" / "triage"
        (tri / "sheet_001.jpg").write_bytes(b"\xff\xd8placeholder")
        (root / "editing").mkdir()
        (root / "editing" / "state.md").write_text("# State\n\nStage 3 <b>review</b>\n")
        out = Path(ok("status_page.py", root, "--config", cfg_path).strip().splitlines()[-1])
        assert out.resolve() == (root / ".film-editor" / "STATUS.html").resolve() and out.exists()
        page = out.read_text()
        assert "<title>Example Year Film status</title>" in page and "<h1>Example Year Film</h1>" in page
        assert 'href="analysis/triage/sheet_001.jpg"' in page
        assert "Stage 3 &lt;b&gt;review&lt;/b&gt;" in page, "state.md must be escaped"
        assert "http://" not in page and "https://" not in page, "no external resources"
        out2 = Path(t) / "elsewhere" / "s.html"
        ok("status_page.py", root, "--title", "Plain", "--out", out2)
        assert "<h1>Plain</h1>" in out2.read_text()
        ok("status_page.py", root)
        assert "<h1>Example Film</h1>" in (root / ".film-editor" / "STATUS.html").read_text(), "falls back to the folder name"
        rc, msg = run("status_page.py", Path(t) / "nowhere")
        assert rc != 0 and "no catalogue" in msg and "Traceback" not in msg, msg


# ---------------------------------------------------------------- Apple Photos: one subsystem (fake photos_kit)

FAKE_KIT_SRC = r'''#!/usr/bin/env python3
"""Fake photos_kit: status / index / export from $FAKE_PHOTOS_LIB, following the real helper's contract
(temporary name, size check, 0444, atomic rename, .photoslibrary refusal, exit codes). Calls go to $FAKE_PHOTOS_LOG."""
import json, os, sys
lib = json.load(open(os.environ["FAKE_PHOTOS_LIB"]))
with open(os.environ["FAKE_PHOTOS_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\n")
a = sys.argv[1:]
opt = lambda k: a[a.index(k) + 1] if k in a else None
access = lib["status"] in (3, 4)
if not a:
    sys.exit(64)
if a[0] == "status":
    print(json.dumps({"status": lib["status"], "access": access, "limited": lib["status"] == 4}))
    sys.exit(0)
if a[0] == "export" and any(p.lower().endswith(".photoslibrary") for p in os.path.realpath(opt("--out")).split(os.sep)):
    print("REFUSING: inside a Photos library package", file=sys.stderr)
    sys.exit(64)
if not access:
    print("no Photos access", file=sys.stderr)
    sys.exit(3)
if a[0] == "index":
    rows = [{k: v for k, v in r.items() if k != "data"} for r in lib["resources"]]
    json.dump(rows, open(opt("--out"), "w"))
    sys.exit(0)
if a[0] == "hash":
    import hashlib
    rid, size = opt("--id"), int(opt("--size"))
    for r in lib["resources"]:
        if r["id"] == rid and r.get("size") == size:
            print(hashlib.sha256(r["data"].encode()).hexdigest(), size); sys.exit(0)
    sys.exit(2)
if a[0] == "export":
    rid, size, out = opt("--id"), int(opt("--size")), opt("--out")
    forced = lib.get("export_exit", {}).get(rid)
    if forced:
        print("error: iCloud unavailable (forced)", file=sys.stderr)
        sys.exit(forced)
    for r in lib["resources"]:
        if r["id"] == rid and r.get("size") == size:
            name = opt("--name") or r["name"]
            final = os.path.join(out, name)
            os.makedirs(out, exist_ok=True)
            tmp = os.path.join(out, "." + name + ".part")
            open(tmp, "wb").write(r["data"].encode())
            if os.path.getsize(tmp) != size:
                os.unlink(tmp); sys.exit(1)
            os.chmod(tmp, 0o444)
            try:
                os.link(tmp, final)             # exclusive publish: an existing name is never replaced
            except FileExistsError:
                print("error: exists; not overwritten", file=sys.stderr); sys.exit(1)
            finally:
                os.unlink(tmp)
            print(final, size)
            sys.exit(0)
    print("no original resource of that size", file=sys.stderr)
    sys.exit(2)
sys.exit(64)
'''

FAKE_OSX_SRC = r'''#!/usr/bin/env python3
"""Fake osxphotos: `query --json` prints $FAKE_PHOTOS_LIB's "osxphotos" rows; anything else fails."""
import json, os, sys
if sys.argv[1:2] != ["query"]:
    sys.exit(2)
print("osxphotos update available\n" + json.dumps(json.load(open(os.environ["FAKE_PHOTOS_LIB"])).get("osxphotos", [])))
'''


def epoch(y, m, d, hh=12):
    return time.mktime((y, m, d, hh, 0, 0, 0, 0, -1))


def res(uuid, name, data, media, typ, date, local=True, dur=0.0):
    return {"id": f"{uuid}/L0/001", "name": name, "type": typ, "size": len(data), "local": local, "date": date,
            "media": media, "dur": dur, "data": data}


def photos_library(**extra):
    """Synthetic library: two videos (one iCloud-only), a Live Photo (photo + paired movie), a photo outside the window."""
    lib = {"status": 3, "resources": [
        res("AAAA1111", "IMG_0001.MOV", "video-one-bytes", 2, 2, epoch(2031, 4, 2), dur=12.0),
        res("BBBB2222", "IMG_0002.MOV", "video-two-bytes-longer", 2, 2, epoch(2031, 5, 3), local=False, dur=4.0),
        res("CCCC3333", "IMG_0003.HEIC", "live-photo-still", 1, 1, epoch(2031, 6, 4)),
        {**res("CCCC3333", "IMG_0003.MOV", "live-photo-movie", 1, 9, epoch(2031, 6, 4))},
        res("DDDD4444", "IMG_0004.JPG", "too-early", 1, 1, epoch(2030, 1, 1)),
    ]}
    lib.update(extra)
    (WORK / "library.json").write_text(json.dumps(lib))
    return lib


def kit_calls(cmd=None):
    log = WORK / "calls.log"
    calls = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return [c for c in calls if cmd is None or c[:1] == [cmd]]


def reset_photos(**extra):
    for p in (WORK / "calls.log", PL_index()):
        p.unlink(missing_ok=True)
    return photos_library(**extra)


def PL_index():
    return Path(os.environ["FILM_EDITOR_HOME"]) / "cache" / "photos" / "index.json"


def zero_policy(path=None, warning=0, restricted=0, critical=0):
    path = path or Path(os.environ["FILM_EDITOR_STORAGE_POLICY"])
    path.write_text(json.dumps({"tiers_gb": {"healthy": warning, "warning": warning, "restricted": restricted,
                                             "critical": critical}}))
    return path


@case
def photos_discover_from_the_photokit_index_without_osxphotos():
    reset_photos()
    with tempfile.TemporaryDirectory() as t:
        cat = Path(t) / "Film" / ".film-editor" / "catalog" / "catalog.sqlite"
        r = last_json(ok("media_catalog.py", "discover", cat, "--source", "photos", "--from", "2031-03-01",
                         "--to", "2032-03-01"))
        assert (r["via"], r["returned"], r["new"]) == ("photokit-index", 3, 3), r
        assert stat.S_IMODE(cat.stat().st_mode) == 0o600 and stat.S_IMODE(cat.parent.stat().st_mode) == 0o700
        rows = {x[0].split(":")[-1]: x[1:] for x in q(cat, "SELECT id, kind, original_filename, filesize, in_cloud_only, "
                                                          "photos_id, resource_size, json_extract(meta,'$.duration') FROM assets")}
        assert rows["AAAA1111"] == ("video", "IMG_0001.MOV", 15, 0, "AAAA1111/L0/001", 15, 12.0), rows
        assert rows["BBBB2222"][3] == 1, "iCloud-only original"
        assert rows["CCCC3333"][:2] == ("photo", "IMG_0003.HEIC"), "the Live Photo's still is the original, not its movie"
        libhash = q(cat, "SELECT id FROM assets LIMIT 1")[0][0].split(":")[1]
        assert len(libhash) == 10
        r = last_json(ok("media_catalog.py", "discover", cat, "--source", "photos", "--from", "2031-03-01", "--to", "2032-03-01"))
        assert (r["new"], r["already"], r["changed"]) == (0, 3, 0), r
        assert len(kit_calls("index")) == 1, "the cached index is reused (no second PhotoKit walk)"
        v = last_json(ok("media_catalog.py", "discover", Path(t) / "v.sqlite", "--source", "photos", "--videos-only"))
        assert v["returned"] == 2, v
        lib = json.loads((WORK / "library.json").read_text())       # an edit in Photos: the original's size changes
        lib["resources"][0]["data"] += "-edited"
        lib["resources"][0]["size"] = len(lib["resources"][0]["data"])
        (WORK / "library.json").write_text(json.dumps(lib))
        r = last_json(ok("media_catalog.py", "discover", cat, "--source", "photos", "--refresh"))
        assert (r["new"], r["changed"]) == (1, 1), r                # DDDD4444 now in (no window); AAAA1111 changed
        assert q(cat, "SELECT fetch_state, changed FROM assets WHERE source_ref='AAAA1111'") == [("pending", 1)]
        assert kit_calls("export") == [] and kit_calls("hash") == [], "discovery never downloads"


@case
def photos_discover_enriched_by_osxphotos_keeps_one_identity():
    reset_photos(osxphotos=[
        {"uuid": "AAAA1111", "ismovie": True, "date": "2031-04-02T12:00:00+02:00", "tzname": "Europe/Madrid",
         "original_filename": "IMG_0001.MOV", "original_filesize": 15, "fingerprint": "fp1", "persons": ["Alex", "_UNKNOWN_"],
         "albums": ["Garden"], "labels": ["Grass"], "keywords": ["summer"], "favorite": True,
         "search_info": {"sounds": ["Speech"]}, "exif_info": {"duration": 12.0}},
        {"uuid": "EEEE5555", "ismovie": False, "date": "2031-07-01T09:00:00+02:00", "original_filename": "IMG_0005.HEIC",
         "original_filesize": 9, "albums": ["Not in the index yet"]}])
    FAKE_OSX.write_text(FAKE_OSX_SRC)
    FAKE_OSX.chmod(0o755)
    with tempfile.TemporaryDirectory() as t:
        cat = Path(t) / "c.sqlite"
        env = {"FILM_EDITOR_OSXPHOTOS": str(FAKE_OSX)}
        r = last_json(ok("media_catalog.py", "discover", cat, "--source", "photos", "--from", "2031-03-01", env=env))
        assert r["via"] == "photokit-index+osxphotos" and r["returned"] == 3, r
        row = q(cat, "SELECT persons, albums, labels, favorite, tz, photos_id, src_fingerprint, "
                     "json_extract(meta,'$.search.sounds[0]'), json_extract(meta,'$.resources') FROM assets "
                     "WHERE source_ref='AAAA1111'")[0]
        assert json.loads(row[0]) == ["Alex"] and json.loads(row[1]) == ["Garden"], row
        assert json.loads(row[2]) == ["Grass", "summer"] and row[3] == 1 and row[4] == "Europe/Madrid", row
        assert row[5] == "AAAA1111/L0/001" and row[6].startswith("pk:"), "ids, sizes, fingerprints come from the index"
        assert row[7] == "Speech" and row[8] == 1, row
        assert q(cat, "SELECT count(*) FROM assets WHERE source_ref='EEEE5555'")[0][0] == 0, \
            "an asset missing from the index waits for `--refresh`"
        r = last_json(ok("media_catalog.py", "discover", cat, "--source", "photos", "--from", "2031-03-01"))
        assert (r["via"], r["new"], r["changed"]) == ("photokit-index", 0, 0), r
        assert json.loads(q(cat, "SELECT persons FROM assets WHERE source_ref='AAAA1111'")[0][0]) == ["Alex"], \
            "an index-only pass keeps the enrichment"
        o = last_json(ok("media_catalog.py", "discover", Path(t) / "o.sqlite", "--source", "photos", "--via", "osxphotos",
                         env=env))
        assert o["via"] == "osxphotos" and o["returned"] == 2, o
        assert q(Path(t) / "o.sqlite", "SELECT photos_id, resource_size FROM assets WHERE source_ref='EEEE5555'") == \
            [("EEEE5555/L0/001", 9)]


@case
def photos_fetch_exports_read_only_copies_resumes_and_records_icloud_errors():
    reset_photos(export_exit={"BBBB2222/L0/001": 1})
    zero_policy()
    with tempfile.TemporaryDirectory() as t:
        root = Path(t) / "Film"
        cat = root / ".film-editor" / "catalog" / "catalog.sqlite"
        dest = root / "02 - Footage from Photos"
        ok("media_catalog.py", "discover", cat, "--source", "photos", "--from", "2031-03-01")
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", dest, "--dry-run", "--floor-gb", "0")
        est = last_json(out)
        assert rc == 0 and est["to_fetch"] == 3 and est["dry_run"] and kit_calls("export") == [], out
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", dest, "--floor-gb", "0")
        assert rc == 1, out                                          # done with errors
        assert "[1/3]" in out and "[3/3]" in out and "ETA" in out, out
        files = sorted(p.name for p in dest.iterdir())
        assert files == ["20310402_120000_AAAA1111.mov", "20310604_120000_CCCC3333.heic"], files
        for p in dest.iterdir():
            assert stat.S_IMODE(p.stat().st_mode) == 0o444, p
        st = dict(q(cat, "SELECT source_ref, fetch_state FROM assets"))
        assert st == {"AAAA1111": "done", "BBBB2222": "error", "CCCC3333": "done"}, st
        err = q(cat, "SELECT fetch_error FROM assets WHERE source_ref='BBBB2222'")[0][0]
        assert err.startswith("error:") and "iCloud" in err, err
        assert q(cat, "SELECT local_sha IS NOT NULL FROM assets WHERE source_ref='AAAA1111'") == [(1,)]
        # iCloud back: only the failed asset is asked for again
        photos_library()
        (WORK / "calls.log").unlink()
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", dest, "--floor-gb", "0")
        assert rc == 0 and [c[c.index("--id") + 1] for c in kit_calls("export")] == ["BBBB2222/L0/001"], out
        # resume: a copy written before an interrupted run is adopted, a deleted copy is fetched again
        (WORK / "calls.log").unlink()
        con = sqlite3.connect(cat)
        con.execute("UPDATE assets SET fetch_state='pending', local_path=NULL WHERE source_ref='AAAA1111'")
        con.commit(); con.close()
        victim = dest / "20310604_120000_CCCC3333.heic"
        victim.chmod(0o644); victim.unlink()
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", dest, "--floor-gb", "0")
        est = json.loads([x for x in out.splitlines() if x.startswith("{")][0])
        assert rc == 0 and est["already_present"] == 1 and est["reset"] == 1 and est["to_fetch"] == 1, out
        assert [c[c.index("--id") + 1] for c in kit_calls("export")] == ["CCCC3333/L0/001"]
        assert q(cat, "SELECT count(*) FROM assets WHERE fetch_state='done'")[0][0] == 3
        assert not [p for p in dest.iterdir() if p.name.startswith(".")], "no temporary files left"


@case
def photos_fetch_guards_storage_access_and_photos_library():
    reset_photos()
    with tempfile.TemporaryDirectory() as t:
        cat = Path(t) / "c.sqlite"
        ok("media_catalog.py", "discover", cat, "--source", "photos")
        lib_dest = WORK / "Library.photoslibrary" / "originals"
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", lib_dest)
        assert rc != 0 and "REFUSING" in out and not lib_dest.exists(), out
        refused = zero_policy(Path(t) / "refuse.json", warning=10 ** 6, restricted=10 ** 6, critical=0)
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", Path(t) / "m", env={"FILM_EDITOR_STORAGE_POLICY": str(refused)})
        assert rc == 2 and "storage: REFUSED" in out and kit_calls("export") == [], out
        zero_policy()
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", Path(t) / "m", "--floor-gb", "1000000")
        assert rc == 4 and "stopped before" in out and kit_calls("export") == [], out
        photos_library(status=2)
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", Path(t) / "m", "--floor-gb", "0")
        assert rc == 3 and "no Photos access" in out and kit_calls("export") == [], out
        assert q(cat, "SELECT count(*) FROM assets WHERE fetch_state='pending'")[0][0] == 4, "nothing marked"
        photos_library(export_exit={"AAAA1111/L0/001": 2})
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", Path(t) / "m", "--floor-gb", "0", "--limit", "1",
                      "--kind", "video")
        assert rc == 1 and q(cat, "SELECT fetch_state, fetch_error LIKE 'not-found:%' FROM assets "
                                  "WHERE source_ref='AAAA1111'") == [("error", 1)], out


@case
def photos_fetch_stops_after_destination_replacement_and_resumes():
    reset_photos()
    with tempfile.TemporaryDirectory() as t:
        root = Path(t).resolve()
        cat = root / "c.sqlite"
        dest, detached = root / "media", root / "detached"
        ok("media_catalog.py", "discover", cat, "--source", "photos")
        catalogue = load("media_catalog")

        def detach(exe, photos_id, size, out_dir, name, timeout, *, directory_stat=None):
            assert os.path.samestat(directory_stat, dest.stat())
            dest.rename(detached)
            dest.mkdir()
            return ("error", "drive disappeared")

        with mock.patch.object(catalogue.PL, "export_original", side_effect=detach) as export, \
                mock.patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
            rc = catalogue.main(["fetch", str(cat), "--dest", str(dest), "--floor-gb", "0"])
        assert rc == 2 and export.call_count == 1
        assert not list(dest.iterdir())
        assert q(cat, "SELECT count(*) FROM assets WHERE fetch_state='done'")[0][0] == 0

        dest.rmdir()
        detached.rename(dest)
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", dest, "--floor-gb", "0")
        assert rc == 0 and last_json(out)["done"] == 4, out
        for call in kit_calls("export"):
            assert call[call.index("--out-device") + 1] == str(dest.stat().st_dev)
            assert call[call.index("--out-inode") + 1] == str(dest.stat().st_ino)


@case
def photos_fetch_does_not_commit_a_copy_replaced_during_hashing():
    for replace_directory in (True, False):
        reset_photos()
        with tempfile.TemporaryDirectory() as t:
            root = Path(t).resolve()
            cat, dest = root / "c.sqlite", root / "media"
            ok("media_catalog.py", "discover", cat, "--source", "photos")
            catalogue = load("media_catalog")
            real_digest = catalogue.hashlib.file_digest

            def replace_while_open(stream, algorithm):
                original_path = next(dest.iterdir())
                original = original_path.read_bytes()
                if replace_directory:
                    dest.rename(root / "detached")
                    dest.mkdir()
                else:
                    original_path.rename(root / "detached")
                original_path.write_bytes(bytes(value ^ 255 for value in original))
                return real_digest(stream, algorithm)

            with mock.patch.object(catalogue.hashlib, "file_digest", side_effect=replace_while_open), \
                    mock.patch.object(sys, "path", [str(SCRIPTS), *sys.path]):
                rc = catalogue.main(["fetch", str(cat), "--dest", str(dest), "--floor-gb", "0", "--limit", "1"])
            assert rc == 2 and q(cat, "SELECT count(*) FROM assets WHERE local_sha IS NOT NULL") == [(0,)]
            assert len(list(dest.iterdir())) == 1, "leave the replacement untouched"


@case
def photos_lib_export_contract_and_shared_module():
    pl, pv, pi = load("photos_lib"), load("photos_verify"), load("photos_import")
    reset_photos(export_exit={"BBBB2222/L0/001": 1})
    with tempfile.TemporaryDirectory() as t:
        out = Path(t).resolve() / "out"
        r = pl.export_original(str(FAKE_KIT), "AAAA1111/L0/001", 15, out, "a.mov")
        assert r == ("ok", str(out / "a.mov"), 15), r
        assert stat.S_IMODE((out / "a.mov").stat().st_mode) == 0o444
        r = pl.export_original(str(FAKE_KIT), "AAAA1111/L0/001", 15, out, "a.mov")
        assert r[0] == "error" and "exists" in r[1], ("an existing name is never replaced or accepted", r)
        assert pl.export_original(str(FAKE_KIT), "BBBB2222/L0/001", 22, out, "b.mov")[0] == "error"
        assert pl.export_original(str(FAKE_KIT), "ZZZZ/L0/001", 5, out, "z.mov")[0] == "not-found"
        n = len(kit_calls("export"))
        try:
            pl.export_original(str(FAKE_KIT), "AAAA1111/L0/001", 15, WORK / "Library.photoslibrary" / "x", "a.mov")
            raise AssertionError("must refuse")
        except SystemExit as e:
            assert "REFUSING" in str(e)
        assert len(kit_calls("export")) == n, "refused before the helper runs"
        photos_library(status=2)
        assert pl.export_original(str(FAKE_KIT), "AAAA1111/L0/001", 15, out, "c.mov")[0] == "no-access"
    # one subsystem: verify and import use the same index, matcher and helper as the catalogue
    assert pv.PL.load_index.__module__ == "photos_lib" and pv.Matcher.__module__ == "photos_lib"
    assert pv.index_path() == pl.index_path() and pv.cache_dir() == pl.cache_dir()
    assert "photos_lib" in (SCRIPTS / "photos_import.py").read_text()
    assert pl.primary_resource([{"type": 9, "media": 1}, {"type": 1, "media": 1}])["type"] == 1
    assert pl.primary_resource([{"type": 6, "media": 2}, {"type": 2, "media": 2}])["type"] == 2
    assert pl.library_hash("/x/A.photoslibrary") == pl.library_hash("/x/A.photoslibrary") != pl.library_hash("/y")
    st = load("swift_tools")
    made = []
    with mock.patch.object(st.sys, "platform", "darwin"), mock.patch.object(st.shutil, "which", return_value="/s"):
        exe = st.compiled("contact_sheet", run=lambda cmd, **k: (made.append(cmd), Path(cmd[-1]).write_text("x"),
                                                                    subprocess.CompletedProcess(cmd, 0, "", ""))[2])
    assert Path(exe).parent == Path(os.environ["FILM_EDITOR_HOME"]) / "cache" / "bin" and len(made) == 1
    assert Path(exe).name.startswith("contact_sheet-")


@case
def photos_kit_swift_refuses_before_touching_photos():
    if not HAVE_SWIFT:
        raise Skip("swiftc on macOS needed")
    with tempfile.TemporaryDirectory() as t:
        exe = Path(t) / "photos_kit"
        r = subprocess.run(["swiftc", "-O", str(SCRIPTS / "photos_kit.swift"), "-o", str(exe)], capture_output=True,
                           text=True)
        assert r.returncode == 0, r.stderr[-800:]
        lib = Path(t) / "Lib.photoslibrary"
        lib.mkdir()
        for args in (["export", "--id", "X/L0/001", "--size", "5", "--out", str(lib / "originals")],
                     ["export", "--id", "X/L0/001", "--size", "5", "--out", str(Path(t) / "o"), "--name", "../x"],
                     ["export", "--id", "X/L0/001", "--out", str(Path(t) / "o")]):
            r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=60)
            assert r.returncode == 64, (args, r.stderr)
        assert list(lib.iterdir()) == [] and not (Path(t) / "o").exists()
    src = (SCRIPTS / "photos_kit.swift").read_text()
    body = src[src.index("func export("):]
    assert "renamex_np(tmp.path, final.path, UInt32(RENAME_EXCL))" in body, "publish must be exclusive"
    assert "resumed run" not in body, "an existing file is never accepted by size alone"


@case
def catalog_evidence_and_dupes():
    reset_photos()
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat = project(t)
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        ok("media_catalog.py", "discover", cat, "--source", "photos")
        pv = load("photos_verify")
        f = foot / "c_garden.mp4"
        st = f.stat()
        pv.append_private(root / pv.RESULTS_REL, {"path": "01 - Footage/c_garden.mp4", "size": st.st_size,
                                                  "mtime_ns": st.st_mtime_ns, "status": "verified",
                                                  "expected_sha256": "0" * 64, "match": "strong"})
        r = last_json(ok("media_catalog.py", "evidence", cat, "--project", root))
        assert r["considered"] == 8 and r["photos_verified"] == 1, r
        assert q(cat, "SELECT photos_evidence LIKE 'photos-verified %' FROM assets WHERE photos_evidence IS NOT NULL") == [(1,)]
        assert json.loads(ok("media_catalog.py", "status", cat))["photos_verified"] == [[1]]
        con = sqlite3.connect(cat)                    # the same clip as a folder file and in Photos
        con.execute("UPDATE assets SET original_filename='IMG_0001.MOV', filesize=15 WHERE original_filename='d_kitchen.mp4'")
        con.commit(); con.close()
        d = json.loads(ok("media_catalog.py", "dupes", cat))
        assert d["exact"] == [] and len(d["same_name_and_size"]) == 1, d
        assert sorted(d["same_name_and_size"][0]["sources"]) == ["fs", "photos"]


@case
def transcription_shares_whisper_discovery_with_song_manifest():
    w, sm = load("whisper_local"), load("song_manifest")
    assert sm.DEFAULT_MODEL == w.DEFAULT_MODEL and "whisper_local" in (SCRIPTS / "transcribe.py").read_text()
    home = Path(os.environ["FILM_EDITOR_HOME"])
    assert w.model_path() == home / "models" / "ggml-large-v3-turbo.bin" and w.cli() == "whisper-cli"
    with mock.patch.dict(os.environ, {"FILM_EDITOR_WHISPER_MODEL": "/m/x.bin", "FILM_EDITOR_WHISPER_CLI": "/b/wc"}):
        assert w.model_path() == Path("/m/x.bin") and w.cli() == "/b/wc"
        try:
            sm.transcribe_window("/nowhere.mp4", 0, 1)
            raise AssertionError("must fail")
        except sm.ManifestError as e:
            assert "/m/x.bin" in str(e)
    if not HAVE_FFMPEG:
        raise Skip("ffmpeg needed for the end-to-end transcription")
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat = project(t)
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        ok("media_catalog.py", "probe", cat)
        model = Path(t) / "model.bin"
        model.write_bytes(b"synthetic")
        cli = Path(t) / "fake-whisper"
        cli.write_text("#!/usr/bin/env python3\nimport json, sys\na = sys.argv\n"
                       "json.dump(json.loads(open(%r).read()), open(a[a.index('-of') + 1] + '.json', 'w'))\n"
                       % str(Path(t) / "w.json"))
        cli.chmod(0o755)
        (Path(t) / "w.json").write_text(json.dumps(WHISPER))
        env = {"FILM_EDITOR_WHISPER_MODEL": str(model), "FILM_EDITOR_WHISPER_CLI": str(cli)}
        r = last_json(ok("transcribe.py", cat, "--min-dur", "0.5", "--workers", "1", env=env))
        assert r["done"] == 7 and r["failed"] == 0, r
        tr = root / ".film-editor" / "transcripts"
        assert len(list(tr.glob("*.json"))) == 7 and stat.S_IMODE(tr.stat().st_mode) == 0o700
        assert q(cat, "SELECT count(*) FROM segments WHERE kind='speech'")[0][0] == 7 * 6
        digest = hashlib.sha256(b"synthetic").hexdigest()
        ledger = json.loads((root / ".film-editor" / "model_provenance.json").read_text())
        assert [(e["file"], e["size"], e["sha256"], e["source"], e["status"]) for e in ledger["entries"]] == \
            [("model.bin", 9, digest, "user-supplied, unverified", "recorded")], ledger
        assert str(t) not in json.dumps(ledger), "no machine path in the provenance record"
        assert all(json.loads(f.read_text())["_model_sha256"] == digest for f in tr.glob("*.json"))
        con = sqlite3.connect(cat)
        con.execute("UPDATE assets SET transcribe_state='pending'")
        con.commit(); con.close()
        ledger_file = root / ".film-editor" / "model_provenance.json"
        ledger_file.unlink()                     # as in a production transcribed before recording existed
        r = last_json(ok("transcribe.py", cat, "--min-dur", "0.5", "--workers", "1", env=env))
        assert r["cached"] == 7 and r["done"] == 0, "unchanged files reuse the cached whisper output"
        entries = json.loads(ledger_file.read_text())["entries"]
        assert [(e["sha256"], e["status"]) for e in entries] == [(digest, "recorded")], "cached runs record the model"
        ledger_file.unlink()
        r = last_json(ok("transcribe.py", cat, "--min-dur", "0.5", "--workers", "1", env=env))
        assert r == {"done": 0, "cached": 0, "failed": 0, "audio_s": 0.0, "compute_s": 0.0}, r
        assert json.loads(ledger_file.read_text())["entries"][0]["sha256"] == digest, "nothing left: still recorded"


@case
def photos_fetch_never_adopts_an_unverified_same_size_file():
    reset_photos()
    zero_policy()
    with tempfile.TemporaryDirectory() as t:
        cat = Path(t) / "c.sqlite"
        dest = Path(t) / "managed"
        ok("media_catalog.py", "discover", cat, "--source", "photos", "--from", "2031-03-01")
        dest.mkdir()
        same = dest / "20310402_120000_AAAA1111.mov"        # the right bytes, left by an interrupted run
        same.write_text("video-one-bytes")
        other = dest / "20310503_120000_BBBB2222.mov"        # same name and size, different bytes
        other.write_text("x" * len("video-two-bytes-longer"))
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", dest, "--floor-gb", "0")
        st = dict(q(cat, "SELECT source_ref, fetch_state FROM assets"))
        assert st == {"AAAA1111": "done", "BBBB2222": "conflict", "CCCC3333": "done"}, (st, out)
        assert other.read_text() == "x" * 22, "a conflicting file is left as it was"
        assert "conflict" in q(cat, "SELECT fetch_error FROM assets WHERE source_ref='BBBB2222'")[0][0]
        hashed = [c[c.index("--id") + 1] for c in kit_calls("hash")]
        assert sorted(hashed) == ["AAAA1111/L0/001", "BBBB2222/L0/001"], hashed
        assert [c[c.index("--id") + 1] for c in kit_calls("export")] == ["CCCC3333/L0/001"]
        sha = q(cat, "SELECT local_sha FROM assets WHERE source_ref='AAAA1111'")[0][0]
        assert sha == hashlib.sha256(b"video-one-bytes").hexdigest(), sha
        # a recorded SHA-256 lets a later run adopt without asking Photos; a changed file is never adopted
        (WORK / "calls.log").unlink()
        con = sqlite3.connect(cat)
        con.execute("UPDATE assets SET fetch_state='pending' WHERE source_ref IN ('AAAA1111','CCCC3333')")
        con.commit(); con.close()
        heic = dest / "20310604_120000_CCCC3333.heic"
        heic.chmod(0o644); heic.write_text("live-photo-XXXXX"); heic.chmod(0o444)   # same size, other bytes
        rc, out = run("media_catalog.py", "fetch", cat, "--dest", dest, "--floor-gb", "0")
        st = dict(q(cat, "SELECT source_ref, fetch_state FROM assets"))
        assert st["AAAA1111"] == "done" and st["CCCC3333"] == "conflict", (st, out)
        assert [c[c.index("--id") + 1] for c in kit_calls("hash")] == ["BBBB2222/L0/001"], kit_calls()


@case
def photos_lib_hash_original_contract():
    pl = load("photos_lib")
    reset_photos()
    assert pl.hash_original(str(FAKE_KIT), "AAAA1111/L0/001", 15) == \
        ("ok", hashlib.sha256(b"video-one-bytes").hexdigest(), 15)
    assert pl.hash_original(str(FAKE_KIT), "ZZZZ/L0/001", 5)[0] == "not-found"


@case
def catalog_query_is_read_only_and_creates_nothing():
    with tempfile.TemporaryDirectory() as t:
        root, foot, cat = project(t)
        ok("media_catalog.py", "discover", cat, "--source", "fs", "--dir", foot)
        assert ok("media_catalog.py", "query", cat, "SELECT count(*) FROM assets").strip() == "8"
        before = sorted(p.name for p in Path(t).rglob("*"))
        for sql in (f"ATTACH '{Path(t) / 'x.db'}' AS x", "DETACH x", "PRAGMA journal_mode=DELETE",
                    "DELETE FROM assets", "CREATE TABLE z(a)", "UPDATE assets SET notes='x'"):
            rc, out = run("media_catalog.py", "query", cat, sql)
            assert rc != 0 and "Traceback" not in out, (sql, out)
        assert not (Path(t) / "x.db").exists()
        assert sorted(p.name for p in Path(t).rglob("*")) == before
        assert q(cat, "SELECT count(*) FROM assets")[0][0] == 8
        rc, out = run("media_catalog.py", "query", Path(t) / "none.sqlite", "SELECT 1")
        assert rc != 0 and not (Path(t) / "none.sqlite").exists(), out


def setup():
    ENV.apply()
    FAKE_KIT.write_text(FAKE_KIT_SRC)
    FAKE_KIT.chmod(0o755)
    (WORK / "Library.photoslibrary").mkdir(exist_ok=True)
    zero_policy()
    photos_library()


setUpModule = setup
tearDownModule = ENV.restore


def main():
    only = sys.argv[sys.argv.index("-k") + 1] if "-k" in sys.argv else ""
    passed = failed = skipped = 0
    setup()
    try:
        for fn in CASES:
            if only not in fn.__name__:
                continue
            try:
                fn()
                print(f"PASS  {fn.__name__}")
                passed += 1
            except Skip as e:
                print(f"SKIP  {fn.__name__}: {e}")
                skipped += 1
            except Exception as e:                     # noqa: BLE001 - report every failure and continue
                print(f"FAIL  {fn.__name__}: {type(e).__name__}: {e}")
                failed += 1
    finally:
        if "tmp" in _MASTER:
            _MASTER["tmp"].cleanup()
    print(f"\n{passed} passed, {failed} failed, {skipped} skipped")
    return 1 if failed else 0


from fe_testkit import cases_testcase  # noqa: E402
Cases = cases_testcase(__name__, CASES, Skip)


if __name__ == "__main__":
    sys.exit(main())
