#!/usr/bin/env python3
"""SPLICE87 Voice Lab: a local, reusable voice library for narration. Register an authorised voice, ingest and clean
its recordings, build performance profiles (zero-shot cloning), audition engines blind, narrate an approved script by
scene and paragraph, regenerate single paragraphs, and export 48 kHz PCM WAV for Premiere. Standard library +
ffmpeg/ffprobe; whisper.cpp for transcription (optional); the speech engines run in their own environment through a
separate worker process (assets/voice-lab/). Guidance: references/voice-lab.md.

  voice_lab.py init --library DIR --engine-home DIR [--archive DIR] [--sessions DIR]
  voice_lab.py doctor [--json]                         hardware, storage, environment, models, backend selection
  voice_lab.py setup [--engines E1,E2] [--yes]         create the engine environment and fetch pinned models (once)
  voice_lab.py register --id ID --owner NAME --consent self|written --consent-statement TEXT|--consent-file F
                        --languages en,es [--consent-record REF]
  voice_lab.py ingest --id ID FILE [FILE ...] [--lang en|es] [--register natural|...] [--transcript TEXT]
                        [--denoise off|light] [--force] [--accept-rejected]
  voice_lab.py clone --id ID --profile P --lang L [--engine E] [--segment SEG_ID] [--replace]
  voice_lab.py train --id ID [--engine E]              refused unless the engine can fine-tune on this host
  voice_lab.py list [--id ID] [--json]
  voice_lab.py audition --id ID [--profiles P1,P2] [--engines E1,E2] [--lang L] [--takes N] [--sides F] [--out DIR]
  voice_lab.py narrate --id ID --profile P --script SCRIPT.md|.json --out DIR [--engine E] [--takes N] [--lang L]
  voice_lab.py regenerate --session DIR --para S03.P2 [--takes N] [--profile P] [--select TAKE]
  voice_lab.py export --session DIR --to DIR [--name PREFIX]
  voice_lab.py lexicon --id ID --lang L [--set "TERM=respelling" ...] [--remove TERM ...]
  voice_lab.py approve --id ID --profile P --lang L [--engine E] --by NAME --scope TEXT
  voice_lab.py archive --id ID [--to DIR]
  voice_lab.py note --id ID --kind identity|review [--lang L] [--engine E] [--verdict V] [--session DIR] --text TEXT
  voice_lab.py mic-check --mode quiet|speech [--device NAME] [--seconds N] [--json]   live room and level check (macOS)

Private data (recordings, transcripts, consent, references, generated audio) lives only in the library and session
folders configured with init (by default on the production drive), never in this repository; nothing is uploaded.
An approval is a human decision after listening: no command here approves a voice on its own.
Exit codes: 0 ok, 1 failed, 2 usage or configuration error, 3 refused (consent, storage, memory, capability).
"""
import argparse
import atexit
import contextlib
import datetime as _dt
import fcntl
import hashlib
import html
import json
import math
import os
import platform
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from array import array
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import voice_identity  # noqa: E402
import voice_screen  # noqa: E402
import whisper_local  # noqa: E402
from splice_home import data_home  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets" / "voice-lab"
REGISTERS = ("natural", "documentary", "reflective", "energetic", "intimate", "dramatic", "curious")
LANGS = ("en", "es")
GiB = 1024 ** 3
PROCESSED_TARGET_LUFS = -20.0      # dialogue stem level for the edit; the final mix sets programme loudness
PROCESSED_TP = -2.0
SR = 48000


class Refused(Exception):
    pass


class LabError(Exception):
    pass


# ------------------------------------------------------------------ basics

def now():
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()


def sha256(path, block=1 << 20):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(block), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path):
    return json.loads(Path(path).read_text())


def run(cmd, check=True, timeout=None, **kw):
    """Every subprocess Voice Lab starts goes through here: a time limit, and the storage watchdog (GUARD)."""
    r = guarded_run([str(c) for c in cmd], timeout=timeout or DEFAULT_TIMEOUT_S, **kw)
    if check and r.returncode:
        raise LabError(f"{Path(str(cmd[0])).name} failed: {r.stderr.strip()[-400:]}")
    return r


# ------------------------------------------------------------------ storage guard
# Incident 2026-12-18: a test fixture made ffmpeg generate silence without end and filled the internal disk with a
# 138 GiB temporary WAV. Per-file caps are not enough. Every command now runs under one guard: temporary files go
# only to Voice Lab's own scratch folder on the production drive, every subprocess has a time limit and a watchdog
# on the job's total growth, the internal disk's permanent minimum aborts a heavy job, and abandoned scratch is
# swept. See references/voice-lab.md, Storage safety.

DEFAULT_TIMEOUT_S = 1800          # one ffmpeg/ffprobe/whisper call
INTERNAL_MIN_FREE_GIB = 100.0     # the studio's permanent internal minimum
JOB_BUDGET_GIB = 20.0             # total growth one command may cause in its scratch and output folders
WATCH_EVERY_S = 0.25            # how often the watchdog measures; overshoot is bounded by write speed x this
HEAVY = {"setup", "ingest", "clone", "audition", "narrate", "regenerate", "export", "archive", "mic-check"}


class Guard:
    """The storage state of the running command: where it may grow, by how much, and the internal floor."""

    def __init__(self):
        self.cfg = None
        self.watch = []           # folders whose growth counts against the budget
        self.base = {}            # their size when the command started
        self.budget = None        # bytes, or None (no budget: tests of the guard itself, list, doctor)
        self.internal_min = None  # GiB; None = not enforced
        self.dirs = []            # scratch folders this process created
        self.ticks = 0

    def start(self, cfg, watch, budget_gib, internal_min_gib):
        self.cfg, self.budget = cfg, (budget_gib * GiB if budget_gib else None)
        self.internal_min = internal_min_gib
        self.watch = [Path(w) for w in watch if w]
        self.base = {w: dir_bytes(w) for w in self.watch}

    def check(self):
        """Raise Refused when the job broke its budget or the internal disk fell below its minimum."""
        if self.internal_min is not None:
            free = internal_free_gib()
            if free < self.internal_min:
                raise Refused(f"internal disk fell to {free:.1f} GiB free, below the {self.internal_min:g} GiB "
                              "permanent minimum: job stopped safely, nothing more is written")
        if self.budget is not None:
            grown = sum(max(0, dir_bytes(w) - self.base.get(w, 0)) for w in self.watch)
            if grown > self.budget:
                raise Refused(f"storage budget exceeded: this job grew its folders by {grown / GiB:.2f} GiB "
                              f"(budget {self.budget / GiB:g} GiB): stopped and its scratch removed")


GUARD = Guard()


def dir_bytes(path):
    total, p = 0, Path(path)
    if not p.exists():
        return 0
    if p.is_file():
        return p.stat().st_size
    for root, _dirs, files in os.walk(p):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def internal_free_gib():
    return free_bytes(Path.home()) / GiB


def guarded_run(cmd, timeout=DEFAULT_TIMEOUT_S, **kw):
    """subprocess.run with a hard time limit and the GUARD watchdog: the child is killed the moment the job's
    folders outgrow their budget or the internal disk falls below its minimum."""
    kw.setdefault("text", True)
    kw.pop("text")
    try:  # the child's text output, kept off pipes (a long child can block on a full pipe) and off the internal disk
        tdir = str(scratch_root(GUARD.cfg)) if GUARD.cfg else None
    except (LabError, Refused):
        tdir = None
    out_f = tempfile.TemporaryFile(mode="w+", dir=tdir, errors="replace")
    err_f = tempfile.TemporaryFile(mode="w+", dir=tdir, errors="replace")
    proc = subprocess.Popen(cmd, stdout=out_f, stderr=err_f, **kw)
    t0, problem = time.time(), None
    try:
        while proc.poll() is None:
            time.sleep(WATCH_EVERY_S)
            if time.time() - t0 > timeout:
                problem = subprocess.TimeoutExpired(cmd, timeout)
                break
            try:
                GUARD.check()
            except Refused as e:
                problem = e
                break
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    out_f.seek(0)
    err_f.seek(0)
    r = subprocess.CompletedProcess(cmd, proc.returncode, out_f.read(), err_f.read())
    out_f.close()
    err_f.close()
    if problem:
        cleanup_scratch()
        raise problem
    return r


def scratch_root(cfg):
    """Voice Lab's only place for temporary files: on the production drive, never the internal disk."""
    root = cfg.get("scratch") or (str(Path(cfg["sessions"]).parent / "Scratch") if cfg.get("sessions") else None)
    if not root:
        raise LabError("no scratch folder configured: voice_lab.py init --scratch DIR (on the production drive)")
    root = Path(root).expanduser()
    check_volume_present(root)
    if is_internal(root) and not cfg.get("allow_internal"):
        raise Refused(f"scratch {root} is on the internal disk; Voice Lab's temporary files go to the production "
                      "drive (init --scratch DIR)")
    root.mkdir(parents=True, exist_ok=True)
    return root


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, ValueError, TypeError):
        return False
    except PermissionError:
        return True
    return True


@contextlib.contextmanager
def scratch_dir(prefix):
    """A temporary folder under the scratch root, marked with its owner and removed on exit, on SIGTERM/SIGHUP and
    by the next command's sweep if this process is killed outright."""
    root = scratch_root(GUARD.cfg or load_config())
    d = Path(tempfile.mkdtemp(prefix=f"{prefix}-", dir=root))
    (d / ".owner.json").write_text(json.dumps({"pid": os.getpid(), "started": time.time(),
                                               "command": " ".join(sys.argv[1:3])}))
    GUARD.dirs.append(d)
    if root not in GUARD.watch:
        GUARD.watch.append(root)
        GUARD.base[root] = dir_bytes(root) - dir_bytes(d)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)
        if d in GUARD.dirs:
            GUARD.dirs.remove(d)


def copy_media(src, dst):
    """Copy bytes and modification time, never extended attributes: on exFAT those become '._' sidecar files that
    editors and scripts mistake for media."""
    shutil.copyfile(src, dst)
    st = os.stat(src)
    os.utime(dst, (st.st_atime, st.st_mtime))


def drop_appledouble(folder):
    """Remove '._name' sidecars macOS leaves on exFAT next to files Voice Lab wrote (only when 'name' exists)."""
    removed = 0
    for root, dirs, files in os.walk(folder):
        names = set(files) | set(dirs)
        for f in files:
            if f.startswith("._") and f[2:] in names:
                try:
                    os.remove(os.path.join(root, f))
                    removed += 1
                except OSError:
                    pass
    return removed


def cleanup_scratch():
    for d in list(GUARD.dirs):
        shutil.rmtree(d, ignore_errors=True)
        GUARD.dirs.remove(d)


def sweep_scratch(root):
    """Remove abandoned scratch: only folders Voice Lab marked as its own (.owner.json) whose process is gone.
    Unmarked folders and folders of a live process are never touched."""
    removed = []
    root = Path(root)
    if not root.is_dir():
        return removed
    for d in root.iterdir():
        marker = d / ".owner.json"
        try:  # folders of other users or programs may not even be readable: never ours, skip them
            if not d.is_dir() or not marker.exists():
                continue
            owner = json.loads(marker.read_text())
        except (OSError, ValueError):
            continue
        if owner.get("pid") == os.getpid() or pid_alive(owner.get("pid")):
            continue
        size = dir_bytes(d)
        shutil.rmtree(d, ignore_errors=True)
        removed.append((d.name, size))
    return removed


def _on_signal(signum, _frame):
    cleanup_scratch()
    raise SystemExit(128 + signum)


atexit.register(cleanup_scratch)
for _sig in (signal.SIGTERM, signal.SIGHUP):
    signal.signal(_sig, _on_signal)


def storage_preflight(a, cfg):
    """Start the guard for one command: refuse a heavy job while the internal disk is below its minimum, sweep
    abandoned scratch, and watch the job's scratch and output folders against the budget."""
    heavy = a.cmd in HEAVY
    imin = float(cfg.get("internal_min_free_gib", INTERNAL_MIN_FREE_GIB))
    if heavy and imin > 0:
        free = internal_free_gib()
        if free < imin:
            raise Refused(f"internal disk has {free:.1f} GiB free, below the {imin:g} GiB permanent minimum: heavy "
                          f"Voice Lab work ({a.cmd}) waits until space is recovered")
    watch = []
    if heavy:
        root = scratch_root(cfg)
        for name, size in sweep_scratch(root):
            print(f"swept abandoned scratch {name} ({size / GiB:.2f} GiB)", file=sys.stderr)
        watch.append(root)
        for attr in ("out", "session", "to"):
            v = getattr(a, attr, None)
            if v:
                watch.append(Path(v))
        if getattr(a, "id", None) and cfg.get("library"):
            watch.append(Path(cfg["library"]) / "voices" / a.id)
    GUARD.start(cfg, watch, float(cfg.get("job_budget_gib", JOB_BUDGET_GIB)) if heavy else None,
                imin if heavy and imin > 0 else None)


def need_ffmpeg():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if missing:
        raise LabError(f"missing dependency: {', '.join(missing)} (macOS: brew install ffmpeg)")


def engines_catalogue():
    return read_json(ASSETS / "engines.json")


def engine(name):
    cat = engines_catalogue()
    if name == "fake":
        if os.environ.get("SPLICE87_VOICE_LAB_TEST") != "1":
            raise LabError("engine 'fake' exists for tests only")
        return {"title": "test tone engine", "family": "fake", "environment": None, "model": "fake", "revision": "0",
                "licence_weights": "n/a", "sample_rate": 24000, "languages": list(LANGS), "needs_ref_text": False,
                "memory_gb": 0, "train": False, "train_note": "test engine"}
    if name not in cat["engines"]:
        raise LabError(f"unknown engine {name!r}; known: {', '.join(cat['engines'])}")
    return cat["engines"][name]


def profile_spec(name):
    profiles = engines_catalogue()["profiles"]
    if name not in profiles or name == "about":
        raise LabError(f"unknown profile {name!r}; known: {', '.join(p for p in profiles if p != 'about')}")
    return profiles[name]


def slug(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")


# ------------------------------------------------------------------ configuration and storage

def config_path():
    return Path(os.environ.get("SPLICE87_VOICE_LAB_CONFIG") or data_home() / "voice-lab" / "config.json")


def load_config():
    p = config_path()
    if not p.exists():
        raise LabError(f"Voice Lab is not configured ({p} missing). Run: voice_lab.py init --library DIR "
                       "--engine-home DIR [--archive DIR] (see references/voice-lab.md, Storage)")
    return read_json(p)


def mount_point(path):
    path = Path(path).resolve()
    best, fstype = "/", ""
    out = run(["mount"], check=False).stdout
    for line in out.splitlines():
        m = re.match(r"^(.*?) on (.*?) \(([^,)]+)", line)
        if not m:
            continue
        mp = m.group(2)
        if (str(path) == mp or str(path).startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
            best, fstype = mp, m.group(3)
    return best, fstype


def check_volume_present(path):
    """Never create a missing mount point: a path under /Volumes/<name> needs that volume mounted."""
    parts = Path(path).resolve().parts
    if len(parts) >= 3 and parts[1] == "Volumes" and not Path("/", "Volumes", parts[2]).is_dir():
        raise Refused(f"volume /Volumes/{parts[2]} is not mounted; connect it (never create a missing mount path)")


def volume_uuid(path):
    if sys.platform != "darwin":
        return None
    r = run(["diskutil", "info", mount_point(path)[0]], check=False)
    m = re.search(r"Volume UUID:\s+(\S+)", r.stdout)
    return m.group(1) if m else None


def is_internal(path, cfg=None):
    home_dev = os.stat(Path.home()).st_dev
    p = Path(path)
    while not p.exists():
        p = p.parent
    return os.stat(p).st_dev == home_dev


def free_bytes(path):
    p = Path(path)
    while not p.exists():
        p = p.parent
    st = os.statvfs(p)
    return st.f_bavail * st.f_frsize


def root_floor_gib(path):
    """min_free_gib of the SPLICE87 storage root holding path (storage-roots.json), else 25 GiB."""
    try:
        roots = read_json(data_home() / "storage-roots.json").get("roots", [])
    except (OSError, ValueError):
        roots = []
    rp = str(Path(path).resolve())
    best = None
    for r in roots:
        mp = mount_point(r["path"])[0] if Path(r["path"]).exists() else None
        if mp and mp != "/" and (rp == mp or rp.startswith(mp.rstrip("/") + "/")):
            best = max(best or 0, float(r.get("min_free_gib", 25)))
    return best if best is not None else 25.0


def admit(path, need_bytes, cfg, what):
    """Storage admission for a write of need_bytes under path. Internal: keep the studio safety margin (8 GiB after
    the job) and report the 100 GiB preventive mark without refusing on it. External: keep the root's floor."""
    check_volume_present(path)
    free = free_bytes(path)
    after = (free - need_bytes) / GiB
    if is_internal(path):
        imin = float(cfg.get("internal_min_free_gib", INTERNAL_MIN_FREE_GIB))
        floor = max(float(cfg.get("internal_floor_gib", 8)), imin)
        note = ""
    else:
        floor = float(cfg.get("external_floor_gib") or root_floor_gib(path))
        note = ""
    if after < floor:
        raise Refused(f"{what}: {free / GiB:.1f} GiB free at {path}, {need_bytes / GiB:.2f} GiB needed would leave "
                      f"{after:.1f} GiB, below the {floor:g} GiB floor")
    if note:
        print(note, file=sys.stderr)
    return {"path": str(path), "free_gib": round(free / GiB, 1), "need_gib": round(need_bytes / GiB, 3),
            "floor_gib": floor}


def library(cfg):
    lib = Path(cfg["library"])
    check_volume_present(lib)
    want = (cfg.get("volumes") or {}).get("library")
    if want and lib.exists():
        got = volume_uuid(lib)
        if got and got != want:
            raise Refused(f"the drive mounted at {mount_point(lib)[0]} is not the one the voice library was set up on "
                          f"(volume {got}, expected {want}); connect the right drive")
    return lib


def voice_dir(cfg, vid):
    d = library(cfg) / "voices" / vid
    if not (d / "voice.json").exists():
        raise LabError(f"voice {vid} is not registered (voice_lab.py register)")
    return d


def inside_repo(path):
    try:
        Path(path).resolve().relative_to(ROOT.resolve())
        return True
    except ValueError:
        return False


def cmd_init(a):
    for label, p in (("library", a.library), ("engine home", a.engine_home), ("archive", a.archive),
                     ("sessions", a.sessions), ("scratch", a.scratch)):
        if not p:
            continue
        if inside_repo(p):
            raise Refused(f"{label} {p} is inside the skill repository; private voice data never goes there")
        check_volume_present(p)
    eh = Path(a.engine_home).expanduser()
    eh.mkdir(parents=True, exist_ok=True)
    mp, fs = mount_point(eh)
    if fs.lower() in ("exfat", "msdos", "ntfs") and not a.allow_any_fs:
        raise Refused(f"engine home {eh} is on {fs}: venvs and model weights need APFS (symlinks, no AppleDouble "
                      "files). Use an APFS volume or sparse image (references/voice-lab.md, Storage)")
    cfg = {"schema": "splice87.voice-lab-config/1", "library": str(Path(a.library).expanduser()),
           "engine_home": str(eh), "archive": str(Path(a.archive).expanduser()) if a.archive else None,
           "sessions": str(Path(a.sessions).expanduser()) if a.sessions else None,
           "scratch": str(Path(a.scratch).expanduser()) if a.scratch else None, "created": now(),
           "volumes": {}}
    Path(cfg["library"]).mkdir(parents=True, exist_ok=True)
    for k in ("library", "engine_home", "archive"):
        if cfg[k]:
            cfg["volumes"][k] = volume_uuid(cfg[k] if Path(cfg[k]).exists() else mount_point(cfg[k])[0])
    if a.allow_internal:
        cfg["allow_internal"] = True
    if a.internal_floor_gib is not None:
        cfg["internal_floor_gib"] = a.internal_floor_gib
    old = config_path()
    if old.exists():
        prev = read_json(old)
        cfg = {**prev, **{k: v for k, v in cfg.items() if v is not None}}
    write_json(config_path(), cfg)
    print(f"Voice Lab configured: {config_path()}")
    if not cfg.get("scratch") and cfg.get("sessions"):
        cfg["scratch"] = str(Path(cfg["sessions"]).parent / "Scratch")
    if a.internal_min_free_gib is not None:
        cfg["internal_min_free_gib"] = a.internal_min_free_gib
    write_json(config_path(), cfg)
    for k in ("library", "engine_home", "archive", "sessions", "scratch"):
        if cfg.get(k):
            print(f"  {k:12} {cfg[k]}")
    return 0


def check_private_location(path, cfg, what):
    if inside_repo(path):
        raise Refused(f"{what} {path} is inside the skill repository; private voice data never goes there")
    if is_internal(path) and not cfg.get("allow_internal"):
        raise Refused(f"{what} {path} is on the internal disk; Voice Lab writes voice data and renders to the "
                      "production drive (init --sessions, or pass an --out on it)")


# ------------------------------------------------------------------ host and environment

def host_info():
    info = {"os": platform.system(), "os_version": platform.mac_ver()[0] or platform.release(),
            "arch": platform.machine(), "python": platform.python_version()}
    if sys.platform == "darwin":
        def sysctl(k):
            return run(["sysctl", "-n", k], check=False).stdout.strip()
        info.update(chip=sysctl("machdep.cpu.brand_string"), cores=int(sysctl("hw.ncpu") or 0),
                    memory_gb=round(int(sysctl("hw.memsize") or 0) / 1e9, 1))
    info["available_memory_gb"] = available_memory_gb()
    return info


def available_memory_gb():
    """Memory a new process can take without paging: macOS memory_pressure's free percentage, else vm_stat's free +
    inactive + purgeable + speculative pages, else Linux MemAvailable."""
    if sys.platform != "darwin":
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return round(int(line.split()[1]) * 1024 / 1e9, 1)
        except OSError:
            return None
        return None
    mp = run(["memory_pressure", "-Q"], check=False).stdout
    m = re.search(r"free percentage:\s*(\d+)%", mp)
    total = re.search(r"system has (\d+)", mp)
    if m and total:                    # Apple's own measure: counts memory the system can reclaim without paging
        return round(int(total.group(1)) * int(m.group(1)) / 100 / 1e9, 1)
    out = run(["vm_stat"], check=False).stdout
    page = int(re.search(r"page size of (\d+)", out).group(1)) if "page size of" in out else 16384
    pages = 0
    for key in ("Pages free", "Pages inactive", "Pages purgeable", "Pages speculative"):
        m = re.search(rf"{key}:\s+(\d+)", out)
        pages += int(m.group(1)) if m else 0
    return round(pages * page / 1e9, 1)


def backend():
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return "mlx"
    return None


def env_python(cfg, env="mlx"):
    return Path(cfg["engine_home"]) / f"env-{env}" / "bin" / "python"


def hf_hub_dir():
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"])
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]) / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"


def model_cached(spec):
    snap = hf_hub_dir() / ("models--" + spec["model"].replace("/", "--")) / "snapshots" / spec["revision"]
    return snap.is_dir() and any(p for p in snap.glob("*.safetensors") if not p.name.startswith("._"))


def model_problem(spec):
    """Why a cached model cannot load, or None. A film on 2026-12-23 lost two whole batches to this: the engine reports
    only "Speech tokenizer not loaded", once per take, after a load of up to half an hour."""
    snap = hf_hub_dir() / ("models--" + spec["model"].replace("/", "--")) / "snapshots" / spec["revision"]
    if spec["family"] != "qwen3":
        return None
    # the engine lists speech_tokenizer/ with a pattern that also matches dotfiles; root weights are not affected
    ghosts = sorted(str(p.relative_to(snap)) for p in (snap / "speech_tokenizer").glob("._*.safetensors"))
    if ghosts:
        return (f"{len(ghosts)} macOS companion file(s) would be read as model weights ({ghosts[0]}): this copy was made "
                "on a drive without extended attributes. Remove the ._* files from the model folder, or use a clean copy")
    weights = list((snap / "speech_tokenizer").glob("*.safetensors"))
    if not weights:
        return "speech_tokenizer/ has no weights: the download is incomplete; run voice_lab.py setup --yes again"
    empty = [p.name for p in weights if not p.exists() or p.stat().st_size == 0]
    if empty:
        return (f"speech_tokenizer/{empty[0]} is empty or its link is broken: remove it and the file it "
                "points to in blobs/, then run voice_lab.py setup --yes again")
    return None


def cmd_doctor(a):
    out = {"host": host_info(), "backend": backend(), "checks": []}

    def add(name, ok, detail):
        out["checks"].append({"check": name, "ok": bool(ok), "detail": detail})

    add("ffmpeg/ffprobe", shutil.which("ffmpeg") and shutil.which("ffprobe"), "needed for every audio step")
    w = whisper_local.model_path()
    add("whisper.cpp", whisper_local.cli_found(whisper_local.cli()) and w.is_file(),
        f"transcription of recordings and takes ({w})")
    try:
        cfg = load_config()
    except LabError as e:
        add("configuration", False, str(e))
        cfg = None
    if cfg:
        add("configuration", True, str(config_path()))
        for k in ("library", "engine_home", "archive"):
            if cfg.get(k):
                p = Path(cfg[k])
                present = p.exists()
                detail = f"{p}"
                if not present and k == "archive":
                    try:
                        check_volume_present(p)
                        present, detail = True, f"{p} (created on the first archive)"
                    except Refused as e:
                        detail = str(e)
                if present:
                    detail += f" ({free_bytes(p) / GiB:.0f} GiB free, {'internal' if is_internal(p) else 'external'}"
                    detail += f", {mount_point(p)[1]})"
                add(k, present, detail)
        py = env_python(cfg)
        add("engine environment", py.exists(), f"{py} (voice_lab.py setup creates it)")
        for name, spec in engines_catalogue()["engines"].items():
            problem = model_problem(spec) if model_cached(spec) else None
            add(f"model {name}", model_cached(spec) and not problem, (f"{problem}. " if problem else "") +
                f"{spec['model']}@{spec['revision'][:10]} "
                f"({spec['download_gb']} GB, weights {spec['licence_weights']}, train: "
                f"{'yes' if spec['train'] else 'no'})")
    home_free = free_bytes(Path.home()) / GiB
    add("internal free space", home_free >= 8, f"{home_free:.0f} GiB free (100 GiB is the preventive mark; "
        "Voice Lab keeps models, datasets and renders off the internal disk)")
    if out["backend"] is None:
        add("backend", False, "no supported speech backend on this host (Voice Lab engines need Apple Silicon/MLX)")
    else:
        add("backend", True, f"{out['backend']} ({out['host'].get('chip', '')}, "
            f"{out['host'].get('memory_gb', '?')} GB, {out['host']['available_memory_gb']} GB available now)")
    if a.json:
        print(json.dumps(out, indent=2))
    else:
        for c in out["checks"]:
            print(f"{'ok  ' if c['ok'] else 'MISS'}  {c['check']:22} {c['detail']}")
    return 0 if all(c["ok"] for c in out["checks"]) else 1


def cmd_setup(a):
    cfg = load_config()
    if backend() != "mlx":
        raise Refused("no supported backend on this host: the Voice Lab engines run on Apple Silicon (MLX)")
    names = a.engines.split(",") if a.engines else [engines_catalogue()["default_engine"]]
    specs = {n: engine(n) for n in names}
    todo = {n: s for n, s in specs.items() if not model_cached(s) or model_problem(s)}
    py = env_python(cfg)
    need = sum(s["download_gb"] for s in todo.values()) * 1e9 + (0 if py.exists() else 1.5e9)
    print(f"engine home : {cfg['engine_home']}")
    print(f"environment : {'present' if py.exists() else 'to create (uv, Python 3.12, assets/voice-lab lock)'}")
    for n, s in specs.items():
        print(f"model       : {n:15} {s['model']}@{s['revision'][:10]} "
              f"{'cached' if n not in todo else f'to download, {s['download_gb']} GB'}")
    admit(hf_hub_dir(), need, cfg, "model download")
    if not a.yes:
        print("dry run: nothing changed. Add --yes to create the environment and download the models above.")
        return 0
    if not py.exists():
        uv = shutil.which("uv")
        if not uv:
            raise LabError("uv not found (brew install uv): the environment is created with uv from the lock file")
        envdir = py.parent.parent
        run([uv, "venv", "--python", "3.12", envdir])
        run([uv, "pip", "install", "--python", py, "-r", ASSETS / "requirements-mlx.lock.txt"], timeout=3600)
    for n, s in todo.items():
        print(f"downloading {s['model']}@{s['revision'][:10]} ...")
        run([py, "-c", "import sys; from huggingface_hub import snapshot_download as d; "
             "print(d(sys.argv[1], revision=sys.argv[2]))", s["model"], s["revision"]], timeout=7200,
            env={**os.environ, "HF_HUB_DISABLE_TELEMETRY": "1"})
        if problem := model_problem(s):
            raise LabError(f"{n} was downloaded but still cannot load: {problem}")
    print("setup complete")
    return 0


# ------------------------------------------------------------------ audio helpers

def probe(path):
    r = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels,bits_per_sample:"
             "format=duration", "-select_streams", "a:0", "-of", "json", path])
    j = json.loads(r.stdout)
    st = (j.get("streams") or [{}])[0]
    if not st:
        raise LabError(f"{path}: no audio stream")
    return {"codec": st.get("codec_name"), "sample_rate": int(st.get("sample_rate") or 0),
            "channels": int(st.get("channels") or 0), "duration": float(j.get("format", {}).get("duration") or 0)}


def loudness(path):
    err = run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", path, "-af", "ebur128=peak=true", "-f", "null",
               "-"]).stderr
    tail = err[err.rfind("Summary:"):]

    def num(label):
        m = re.search(label + r":\s+(-?[\d.]+|-inf)", tail)
        return float(m.group(1)) if m and m.group(1) != "-inf" else None
    return {"integrated_lufs": num("I"), "lra": num("LRA"), "true_peak_db": num("Peak")}


def peak_stats(path):
    err = run(["ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-i", path, "-af", "astats=metadata=0", "-f",
               "null", "-"]).stderr
    overall = err[err.rfind("Overall"):] if "Overall" in err else err

    def num(label):
        m = re.search(label + r":\s+(-?[\d.]+|-inf)", overall)
        return float(m.group(1)) if m and m.group(1) != "-inf" else None
    return {"peak_db": num("Peak level dB"), "peak_count": num("Peak count")}


def window_levels(path, win=0.05):
    """Short-window RMS levels (dBFS) at 16 kHz: the 10th percentile approximates the noise floor, the 95th speech."""
    r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", "16000", "-f", "s16le",
                        "-"], capture_output=True, timeout=DEFAULT_TIMEOUT_S)  # to memory, bounded by the input
    if r.returncode:
        raise LabError(f"decode failed: {r.stderr.decode(errors='replace')[-300:]}")
    a = array("h")
    a.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
    n = int(16000 * win)
    levels = []
    for i in range(0, len(a) - n + 1, n):
        w = a[i:i + n]
        ms = sum(x * x for x in w) / n
        levels.append(10 * math.log10(ms / (32768.0 ** 2)) if ms > 0 else -120.0)
    return sorted(levels)


def pct(sorted_vals, p):
    if not sorted_vals:
        return None
    return sorted_vals[min(len(sorted_vals) - 1, int(p / 100 * len(sorted_vals)))]


def validate_recording(path):
    """Measurements and verdict for a source recording. Rejections protect the voice library; warnings ask for a
    listen. Thresholds are deliberately mild: home recordings are fine when the room is quiet."""
    info = probe(path)
    info.update(loudness(path))
    info.update(peak_stats(path))
    lv_all = window_levels(path)
    lv = [x for x in lv_all if x > -100]  # digital silence (an empty stretch of the project) is not room noise
    gap_s = (len(lv_all) - len(lv)) * 0.05
    info["noise_floor_db"] = round(pct(lv, 10), 1) if lv else None
    info["speech_level_db"] = round(pct(lv, 95), 1) if lv else None
    info["snr_db"] = round(info["speech_level_db"] - info["noise_floor_db"], 1) if lv else None
    errors, warnings = [], []
    if info["duration"] < 3:
        errors.append("shorter than 3 s")
    if gap_s >= 1.0:
        errors.append(f"{gap_s:.1f} s of digital silence: the export holds an empty stretch, often an earlier take's "
                      "place in a reused project; export an empty project per take, or trim it")
    if info["sample_rate"] and info["sample_rate"] < 22050:
        errors.append(f"sample rate {info['sample_rate']} Hz (needs 22.05 kHz or more; 48 kHz recommended)")
    if info["codec"] in ("mp3", "aac", "opus", "vorbis"):
        warnings.append(f"lossy source ({info['codec']}); record WAV/AIFF 24-bit for the library")
    if (info["peak_db"] or -99) > -0.3 and (info["peak_count"] or 0) > 8:
        errors.append(f"clipping ({int(info['peak_count'])} samples at {info['peak_db']} dBFS): re-record ~6 dB lower")
    elif (info["true_peak_db"] or -99) > -1:
        warnings.append(f"true peak {info['true_peak_db']} dBTP: very hot, check for distortion")
    if info["snr_db"] is not None and info["snr_db"] < 20:
        errors.append(f"too noisy: about {info['snr_db']} dB between speech and room noise (needs 20 dB or more)")
    elif info["snr_db"] is not None and info["snr_db"] < 30:
        warnings.append(f"audible room noise (speech to noise about {info['snr_db']} dB); a quieter room helps")
    if info["integrated_lufs"] is not None and info["integrated_lufs"] < -38:
        warnings.append(f"very quiet recording ({info['integrated_lufs']} LUFS): move closer or raise the gain")
    info["errors"], info["warnings"] = errors, warnings
    return info


def static_gain_db(meas, target=PROCESSED_TARGET_LUFS, tp_ceiling=PROCESSED_TP):
    if meas["integrated_lufs"] is None:
        return 0.0
    gain = target - meas["integrated_lufs"]
    if meas["true_peak_db"] is not None:
        gain = min(gain, tp_ceiling - meas["true_peak_db"])
    return round(gain, 2)


def clean_recording(src, dst, meas, denoise="off"):
    """Gentle cleanup only: mono, 70 Hz high-pass (rumble), one static gain toward -20 LUFS with true-peak headroom,
    48 kHz 24-bit. No compression, no gating; optional light FFT denoise (6 dB) when asked."""
    chain = ["highpass=f=70"]
    if denoise == "light":
        chain.append("afftdn=nr=6:nf=-50")
    chain.append(f"volume={static_gain_db(meas)}dB")
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", src, "-ac", "1", "-af", ",".join(chain), "-ar", str(SR),
         "-c:a", "pcm_s24le", dst])


def cut(src, dst, start, end, sr=SR, codec="pcm_s24le", fade=0.015):
    dur = max(0.05, end - start)
    af = f"afade=t=in:d={fade},afade=t=out:st={max(0, dur - fade):.3f}:d={fade}"
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", src, "-ac", "1",
         "-af", af, "-ar", str(sr), "-c:a", codec, dst])


def duration(path):
    return probe(path)["duration"]


# ------------------------------------------------------------------ transcription

def transcribe(path, lang, words=False):
    """whisper.cpp segments [{start, end, text}] for a WAV (one per word with words=True); None when whisper.cpp or
    its model is missing."""
    cli, model = whisper_local.cli(), whisper_local.model_path()
    if not whisper_local.cli_found(cli) or not model.is_file():
        return None
    with scratch_dir("vl-asr") as tmp:
        wav = Path(tmp) / "a.wav"
        run(["ffmpeg", "-v", "error", "-nostdin", "-i", path, "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav])
        cmd = [cli, "-m", model, "-f", wav, "-l", lang or "auto", "-oj", "-of", Path(tmp) / "o", "-np", "-mc", "0",
               "-t", str(max(2, min(8, (os.cpu_count() or 4) - 2)))] + (["-ml", "1", "-sow"] if words else [])
        vad = whisper_local.vad_model_path()
        if vad.is_file():
            cmd += ["--vad", "-vm", vad]
        r = run(cmd, check=False)
        j = Path(tmp) / "o.json"
        if r.returncode or not j.exists():
            raise LabError(f"whisper.cpp failed: {r.stderr[-300:]}")
        raw = json.loads(j.read_bytes().decode("utf-8", "replace"))
    segs = []
    for s in raw.get("transcription", []):
        text = (s.get("text") or "").strip()
        if text and not re.fullmatch(r"[\W\s]*", text):
            off = s.get("offsets", {})
            segs.append({"start": off.get("from", 0) / 1000, "end": off.get("to", 0) / 1000, "text": text})
    return segs


def utterances(segs, total, lo=4.0, hi=14.0, pad=0.12):
    """Merge ASR segments into utterances of lo-hi seconds that start and end at segment boundaries."""
    out, cur = [], None
    for s in segs:
        if cur and (s["end"] - cur["start"] > hi or s["start"] - cur["end"] > 1.2):
            out.append(cur)
            cur = None
        if cur is None:
            cur = dict(s)
        else:
            cur["end"], cur["text"] = s["end"], cur["text"] + " " + s["text"]
        if cur["end"] - cur["start"] >= lo and re.search(r"[.!?¿¡…]$", cur["text"]):
            out.append(cur)
            cur = None
    if cur:
        out.append(cur)
    res = []
    for u in out:
        st, en = max(0.0, u["start"] - pad), min(total, u["end"] + pad)
        if en - st >= 1.5:
            res.append({"start": round(st, 3), "end": round(en, 3), "text": re.sub(r"\s+", " ", u["text"]).strip()})
    return res


# ------------------------------------------------------------------ voices

def cmd_register(a):
    cfg = load_config()
    lib = library(cfg)
    check_private_location(lib, cfg, "library")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9-]{2,40}", a.id):
        raise LabError("voice id: upper-case letters, digits and dashes (e.g. NARRATOR-001)")
    statement = a.consent_statement or (Path(a.consent_file).read_text() if a.consent_file else "")
    if not statement.strip():
        raise Refused("a voice is registered only with an explicit consent statement from its owner "
                      "(--consent-statement or --consent-file)")
    if a.consent == "written" and not a.consent_record:
        raise Refused("--consent written needs --consent-record: where the signed authorisation is kept (private)")
    langs = [x.strip() for x in a.languages.split(",") if x.strip()]
    bad = [x for x in langs if x not in LANGS]
    if bad:
        raise LabError(f"unsupported language(s) {bad}; Voice Lab supports {', '.join(LANGS)}")
    d = lib / "voices" / a.id
    if (d / "voice.json").exists() and not a.force:
        raise LabError(f"{a.id} is already registered ({d}); --force updates its record")
    d.mkdir(parents=True, exist_ok=True)
    consent = d / "consent.md"
    consent.write_text(f"# Consent record for synthetic voice {a.id}\n\nOwner: {a.owner}\nKind: {a.consent}\n"
                       f"Recorded: {now()}\nRecord: {a.consent_record or 'this file'}\n\n{statement.strip()}\n")
    voice = {"schema": "splice87.voice/1", "id": a.id, "owner": a.owner, "languages": langs,
             "consent": {"kind": a.consent, "record": "consent.md", "external_record": a.consent_record,
                         "sha256": sha256(consent), "at": now()},
             "scope": a.scope or "narration produced by SPLICE87 for its owner", "created": now(),
             "status": "registered"}
    write_json(d / "voice.json", voice)
    print(f"registered {a.id} ({a.owner}; consent: {a.consent}; languages: {', '.join(langs)}) in {d}")
    return 0


def segments_file(vd):
    return vd / "segments.json"


def load_segments(vd):
    p = segments_file(vd)
    return read_json(p) if p.exists() else {"schema": "splice87.voice-segments/1", "takes": [], "segments": []}


NAME_RE = re.compile(r"^(?P<lang>[a-z]{2})_(?P<register>[a-z]+)_")


def lang_register_for(path, a):
    """Language and register from the options, or else from a kit-style file name: en_documentary_01.wav."""
    m = NAME_RE.match(Path(path).name)
    lang = a.lang or (m and m["lang"])
    register = a.register or (m and m["register"] in REGISTERS and m["register"]) or None
    if not lang:
        raise LabError(f"{Path(path).name}: pass --lang, or name the file <lang>_<register>_<nn>.wav")
    if lang not in LANGS:
        raise LabError(f"{Path(path).name}: unknown language '{lang}' (one of {', '.join(LANGS)})")
    return lang, register or "natural"


def cmd_ingest(a):
    need_ffmpeg()
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    voice = read_json(vd / "voice.json")
    files = [Path(f) for f in a.files]
    missing = [f.name for f in files if not f.is_file()]
    if missing:
        raise LabError(f"no such recording: {', '.join(missing)} (check the exported name, e.g. a doubled dot)")
    plan = {f: lang_register_for(f, a) for f in files}
    for f, (lang, _) in plan.items():
        if lang not in voice["languages"]:
            raise Refused(f"{a.id} is registered for {voice['languages']}, not {lang} ({f.name})")
    admit(vd, sum(f.stat().st_size for f in files) * 4, cfg, "ingest")
    data = load_segments(vd)
    known = {t["sha256"] for t in data["takes"]}
    report = []
    for f in files:
        lang, register = plan[f]
        digest = sha256(f)
        if digest in known and not a.force:
            print(f"skip   {f.name}: already ingested")
            continue
        meas = validate_recording(f)
        rec = {"source": f.name, "sha256": digest, "lang": lang, "register": register, "at": now(),
               "measurements": {k: meas[k] for k in ("codec", "sample_rate", "channels", "duration",
                                                       "integrated_lufs", "true_peak_db", "peak_db", "noise_floor_db",
                                                       "snr_db")},
               "warnings": meas["warnings"], "errors": meas["errors"]}
        status = "REJECT" if meas["errors"] else ("warn  " if meas["warnings"] else "ok    ")
        print(f"{status} {f.name}: {meas['duration']:.1f} s, {meas['integrated_lufs']} LUFS, "
              f"SNR ~{meas['snr_db']} dB" + "".join(f"\n         - {m}" for m in meas["errors"] + meas["warnings"]))
        report.append(rec)
        if meas["errors"] and not a.accept_rejected:
            continue
        if meas["errors"]:
            print("         stored for drafts only (--accept-rejected): profiles built from it cannot be approved")
        take = f"{digest[:10]}"
        (vd / "sources").mkdir(exist_ok=True)
        (vd / "clean").mkdir(exist_ok=True)
        (vd / "segments").mkdir(exist_ok=True)
        stored = vd / "sources" / f"{take}-{slug(f.name)}"
        if not stored.exists():
            copy_media(f, stored)
        clean = vd / "clean" / f"{take}.wav"
        clean_recording(stored, clean, meas, a.denoise)
        total = duration(clean)
        if a.transcript:
            segs = [{"start": 0.0, "end": total, "text": a.transcript.strip()}] if total <= 20 else None
            if segs is None:
                raise LabError(f"{f.name}: --transcript is only for a single utterance of 20 s or less; longer "
                               "recordings are transcribed and segmented with whisper.cpp")
        else:
            asr = transcribe(clean, lang)
            if asr is None:
                raise LabError("whisper.cpp or its model is missing (whisper_local.py shows the paths); pass "
                               "--transcript for a short single-utterance clip")
            segs = utterances(asr, total)
        data["segments"] = [s for s in data["segments"] if s["take"] != take]
        for i, s in enumerate(segs, 1):
            sid = f"{take}-{i:03d}"
            out = vd / "segments" / f"{sid}.wav"
            cut(clean, out, s["start"], s["end"])
            data["segments"].append({"id": sid, "take": take, "lang": lang, "register": register,
                                     "start": s["start"], "end": s["end"], "duration": round(s["end"] - s["start"], 3),
                                     "text": s["text"], "file": f"segments/{sid}.wav", "sha256": sha256(out)})
        rec.update(take=take, stored=str(stored.relative_to(vd)), clean=str(clean.relative_to(vd)),
                   segments=len(segs))
        data["takes"] = [t for t in data["takes"] if t["sha256"] != digest] + [rec]
        write_json(segments_file(vd), data)
        print(f"         {len(segs)} segment(s) transcribed and stored")
    mins = {}
    for t in data["takes"]:
        key = f"{t['lang']}/{t['register']}" + (" (draft: failed checks)" if t.get("errors") else "")
        mins[key] = mins.get(key, 0) + t["measurements"]["duration"] / 60
    print("library:", ", ".join(f"{k} {v:.1f} min" for k, v in sorted(mins.items())) or "empty")
    return 1 if any(r["errors"] for r in report) and not a.accept_rejected else 0


def rejected_source(vd, segment_id):
    """The check failures of the take a segment was cut from: a profile built on it is a draft, never approvable."""
    data = load_segments(vd)
    seg = next((s for s in data["segments"] if s["id"] == segment_id), None)
    take = next((t for t in data["takes"] if seg and t.get("take") == seg["take"]), None)
    return (take or {}).get("errors") or []


def pick_reference(segs, lang, register, prefer=9.0):
    """Best reference for a profile: same language and register, 5-14 s, closest to ~9 s, highest SNR is not known
    per segment so the take order breaks ties. Falls back to the natural register."""
    def pool(reg):
        return [s for s in segs if s["lang"] == lang and s["register"] == reg and 5.0 <= s["duration"] <= 14.5]
    chosen, fallback = pool(register), False
    if not chosen and register != "natural":
        chosen, fallback = pool("natural"), True
    if not chosen:
        chosen, fallback = [s for s in segs if s["lang"] == lang and 4.0 <= s["duration"] <= 15], True
    if not chosen:
        return None, fallback
    return min(chosen, key=lambda s: abs(s["duration"] - prefer)), fallback


def identities(vd):
    return vd / "identities.json"


def profile_id(vid, profile, lang, eng):
    return f"{vid}.{profile}.{lang}.{eng}"


def cmd_clone(a):
    need_ffmpeg()
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    voice = read_json(vd / "voice.json")
    if not (vd / voice["consent"]["record"]).exists():
        raise Refused(f"{a.id}: consent record missing; a profile is built only for a voice with its consent on file")
    spec, pspec = engine(a.engine), profile_spec(a.profile)
    if a.lang not in spec["languages"]:
        raise Refused(f"{a.engine} does not speak {a.lang}")
    segs = load_segments(vd)["segments"]
    if a.segment:
        ref = next((s for s in segs if s["id"] == a.segment), None)
        if not ref:
            raise LabError(f"no segment {a.segment}")
        fallback = ref["register"] != pspec["reference_register"]
    else:
        data = load_segments(vd)
        failed = {t.get("take") for t in data["takes"] if t.get("errors")}
        # takes that passed their checks first; a noisy draft only when the voice has nothing else (still a DRAFT)
        ref, fallback = pick_reference([s for s in segs if s["take"] not in failed], a.lang,
                                       pspec["reference_register"])
        if not ref:
            ref, fallback = pick_reference(segs, a.lang, pspec["reference_register"])
    if not ref:
        raise LabError(f"no usable {a.lang} segment (5-14 s) for {a.id}: ingest recordings first")
    (vd / "refs").mkdir(exist_ok=True)
    pid = profile_id(a.id, a.profile, a.lang, a.engine)
    refwav = vd / "refs" / f"{pid}.wav"
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", vd / ref["file"], "-ac", "1", "-ar", str(spec["sample_rate"]),
         "-c:a", "pcm_s16le", refwav])
    params = dict(pspec.get(spec["family"], {}))
    params.update(language=a.lang, profile=a.profile, source_segment=ref["id"], reference_register=ref["register"],
                  register_fallback=fallback)
    args = ["add", "--registry", identities(vd), "--id", pid, "--role", f"{a.id} {a.profile} ({a.lang})",
            "--origin", "human", "--engine", a.engine, "--model-repo", spec["model"], "--model-revision",
            spec["revision"], "--licence", spec["licence_weights"], "--reference", refwav, "--transcript", ref["text"],
            "--consent-record", f"{a.id}/{voice['consent']['record']} sha256:{voice['consent']['sha256'][:16]}",
            "--params-json", "-", "--note", f"zero-shot clone from segment {ref['id']}"]
    pj = scratch_root(GUARD.cfg or load_config()) / f".params-{os.getpid()}-{random.randrange(10 ** 9)}.json"
    try:
        pj.write_text(json.dumps(params))
        args[args.index("-")] = str(pj)
        if a.replace or pid in voice_identity.load(identities(vd))["voices"]:
            args.append("--replace")
        rc = voice_identity.main([str(x) for x in args])
    finally:
        pj.unlink(missing_ok=True)
    if rc:
        return rc
    note = " (no reference in that register yet: using a natural-register clip)" if fallback else ""
    if rejected_source(vd, ref["id"]):
        note += ("\n  DRAFT: its source recording failed the checks (" + "; ".join(rejected_source(vd, ref["id"])) +
                 "); good for a preview, not for approval")
    print(f"profile {pid}: reference {ref['id']} ({ref['duration']:.1f} s, {ref['register']}){note}\n"
          f"  \"{ref['text'][:110]}\"\nAudition it before narration; approval happens only after listening.")
    return 0


def prosody_sentences(script, scene_id=None):
    """Sentences of a script (or one scene), plain text, with the words its '*word*' marks ask to stress."""
    out = []
    for sc in script["scenes"]:
        if scene_id and sc["id"] != scene_id:
            continue
        for p in sc["paragraphs"]:
            units = [x["text"] for x in p["sentences"]] if p.get("sentences") else [p["text"]]
            joined = " ".join(units)
            for sent in [x for x in SENT.split(joined.strip()) if x.strip()]:
                out.append({"text": plain_text(sent),
                            "emphasis": [w.strip(".,;:!?\"'") for m in EMPH.findall(sent) for w in m.split()]})
    return out


def cmd_prosody(a):
    """Measure sentence closure, pitch resets, stress on the intended words, phrasing and joins, for a narration
    session (every scene) or a recording, against a script. Measurements, not listening."""
    need_ffmpeg()
    cfg = load_config()
    py = env_python(cfg, "mlx")
    if not py.exists():
        raise Refused(f"the analysis runs in the engine environment ({py}); run voice_lab.py setup --yes")
    jobs = []                                  # (id, audio, script, scene, joins)
    if a.session:
        sd = Path(a.session).expanduser()
        sess = read_json(sd / "session.json")
        script = parse_script(a.script or sess["script"]["file"])
        tr = read_json(sd / "transcript.json") if (sd / "transcript.json").exists() else {}
        for sc in sess["scenes"]:
            if a.scene and sc["id"] != a.scene:
                continue
            ends = [c["scene_end"] for c in tr.get("chunks", []) if c.get("scene") == sc["id"]]
            joins = ends[:-1]          # every place two generated pieces meet inside the scene
            jobs.append((f"{sd.name}:{sc['id']}", sd / "scenes" / "processed" / f"{sc['id']}.wav", script, sc["id"], joins))
    else:
        if not (a.audio and a.script):
            raise LabError("give --session, or --audio with --script")
        joins = [float(x) for x in (a.joins or "").split(",") if x.strip()]
        jobs.append((Path(a.audio).name, Path(a.audio), parse_script(a.script), a.scene, joins))
    items = []
    with scratch_dir("vl-prosody") as tmp:
        for k, (iid, audio, script, scene, joins) in enumerate(jobs):
            sents = prosody_sentences(script, scene)
            if not sents:
                raise LabError(f"{iid}: no sentences in the script for scene {scene}")
            wav = Path(tmp) / f"{k}.wav"
            run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", audio, "-ac", "1", "-ar", "16000", "-t", "1200",
                 "-fs", "64M", "-c:a", "pcm_s16le", wav])
            heard = transcribe(wav, a.lang or script.get("language", "en"), words=True)
            if heard is None:
                raise Refused("whisper.cpp or its model is missing: the analysis needs word timings")
            items.append({"id": iid, "audio": str(wav), "sentences": sents, "joins": joins,
                          "words": [[w["start"], w["end"], w["text"]] for w in heard]})
        job, res = Path(tmp) / "job.json", Path(tmp) / "result.json"
        write_json(job, {"items": items})
        r = guarded_run(["nice", "-n", "10", str(py), "-I", str(ASSETS / "prosody_worker.py"), str(job), str(res)],
                        timeout=max(300, 120 * len(items)))
        if r.returncode or not res.exists():
            raise LabError(f"prosody analysis failed: {(r.stderr or '')[-400:]}")
        result = read_json(res)
    for it in result["items"]:
        sm = it.get("summary")
        if not sm:
            print(f"{it['id']}: {it.get('error')}")
            continue
        print(f"{it['id']}: closed {sm['closed_share']} (median {sm['closure_st_median']} st) · resets "
              f"{sm['reset_share']} (median {sm['reset_st_median']} st) · stress on target "
              f"{sm['emphasis_hit_share']} (top 2: {sm['emphasis_top2_share']}) · {sm['words_per_phrase']} words, "
              f"{sm['phrase_s_mean']} s per phrase · joins in speech {sm['joins_in_speech']}/{sm['joins']}")
    if a.out:
        write_json(Path(a.out).expanduser(), result)
        print(f"report   {a.out}")
    print("Measurements, not listening: your ears decide.")
    return 0


REVIEW_LUFS = -23.0


def review_measure(report_path, item=0):
    """A one-line reading of a prosody report for the review page, plus sentence start times for A/B switching."""
    if not report_path or not Path(report_path).exists():
        return "", None
    it = read_json(report_path)["items"][item]
    sm = it.get("summary") or {}
    starts = [x.get("start") if x.get("matched") else None for x in it.get("sentences", [])]
    line = (f"closed {sm.get('closed_share')} · resets {sm.get('reset_share')} · stress on target "
            f"{sm.get('emphasis_hit_share')} · {sm.get('words_per_phrase')} words/phrase · joins in speech "
            f"{sm.get('joins_in_speech')}/{sm.get('joins')}")
    return line, starts


def cmd_review(a):
    """Build (and serve) a listening comparison from a spec: every version matched to the same loudness, instant
    A/B at the same sentence, the owner's own recording as reference, ratings and notes saved to feedback.jsonl."""
    out = Path(a.out).expanduser()
    if not a.serve_only:
        if not a.spec:
            raise LabError("give --spec to build the page (or --serve-only to reopen one)")
        need_ffmpeg()
        spec = read_json(a.spec)
        (out / "audio").mkdir(parents=True, exist_ok=True)
        data = {k: spec.get(k) for k in ("title", "subtitle")}
        data["criteria"] = spec.get("criteria") or ["Sentence endings", "Stress", "Breathing", "Joins", "Sounds like me"]
        data["passages"] = []

        def level(src, name):
            dst = out / "audio" / f"{slug(name)}.wav"
            meas = loudness(src)
            gain = REVIEW_LUFS - (meas["integrated_lufs"] or REVIEW_LUFS)
            run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", src, "-af",
                 f"volume={gain:.2f}dB,alimiter=limit=0.89:level=false", "-ac", "1", "-ar", "48000", "-c:a",
                 "pcm_s24le", "-fs", "200M", dst])
            return f"audio/{dst.name}", round(duration(dst), 3)
        for p in spec["passages"]:
            q = {"id": p["id"], "title": p["title"], "variants": [],
                 "text": EMPH.sub(r"<b>\1</b>", html.escape(p.get("text", "")))}   # marked stress in bold
            if p.get("genuine"):
                g = p["genuine"]
                au, du = level(g["audio"], f"{p['id']}_genuine")
                m, starts = review_measure(g.get("report"))
                q["genuine"] = {"key": "genuine", "label": g.get("label", "Your recording"), "audio": au,
                                "duration": du, "measure": m, "sentences": starts}
            for v in p["variants"]:
                au, du = level(v["audio"], f"{p['id']}_{v['key']}")
                m, starts = review_measure(v.get("report"), v.get("report_item", 0))
                q["variants"].append({"key": v["key"], "label": v["label"], "description": v.get("description", ""),
                                      "audio": au, "duration": du, "measure": m, "sentences": starts})
            data["passages"].append(q)
        write_json(out / "data.json", data)
        shutil.copyfile(ASSETS / "review.html", out / "index.html")
        print(f"review   {out / 'index.html'} ({len(data['passages'])} passage(s), loudness {REVIEW_LUFS} LUFS)")
    if a.serve or a.serve_only:
        serve_review(out, a.port)
    return 0


def serve_review(folder, port):
    """Local only (127.0.0.1): the page, its audio, and POST /feedback appended to feedback.jsonl."""
    import functools
    import http.server

    class H(http.server.SimpleHTTPRequestHandler):
        def send_head(self):
            """Byte ranges, so the browser can seek in the audio (A/B at the same sentence needs it)."""
            rng = self.headers.get("Range")
            path = Path(self.translate_path(self.path))
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng or "")
            if not m or not path.is_file():
                return super().send_head()
            size = path.stat().st_size
            start = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2) or 0))
            end = min(size - 1, int(m.group(2))) if m.group(1) and m.group(2) else size - 1
            if start >= size:
                self.send_error(416)
                return None
            f = open(path, "rb")
            f.seek(start)
            self.send_response(206)
            self.send_header("Content-Type", self.guess_type(str(path)))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            self._remaining = end - start + 1
            return f

        def copyfile(self, source, outputfile):
            left = getattr(self, "_remaining", None)
            if left is None:
                return super().copyfile(source, outputfile)
            while left > 0:
                buf = source.read(min(65536, left))
                if not buf:
                    break
                outputfile.write(buf)
                left -= len(buf)
            self._remaining = None

        def do_POST(self):
            if self.path.rstrip("/").split("/")[-1] != "feedback":
                self.send_error(404)
                return
            n = min(int(self.headers.get("Content-Length") or 0), 200_000)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                self.send_error(400)
                return
            body["at"] = now()
            with open(Path(folder) / "feedback.jsonl", "a") as f:
                f.write(json.dumps(body, ensure_ascii=False) + "\n")
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port),
                                          functools.partial(H, directory=str(Path(folder).resolve())))
    print(f"serving  http://127.0.0.1:{port}/  (notes go to {Path(folder) / 'feedback.jsonl'}; Ctrl-C stops)",
          flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def cmd_train(a):
    spec = engine(a.engine)
    if not spec.get("train"):
        raise Refused(f"train is not available for {a.engine} on this host: {spec.get('train_note', '')} "
                      "Zero-shot profiles (clone) are the supported route.")
    raise Refused("no engine with a verified fine-tuning route is configured")


def get_profile(vd, pid):
    reg = identities(vd)
    if not reg.exists():
        return None
    return voice_identity.load(reg)["voices"].get(pid)


def profile_status(entry):
    return "approved" if voice_identity.current_approvals(entry) else "not approved"


def cmd_list(a):
    cfg = load_config()
    lib = library(cfg)
    out = []
    for vj in sorted((lib / "voices").glob("*/voice.json")) if (lib / "voices").exists() else []:
        v = read_json(vj)
        if a.id and v["id"] != a.id:
            continue
        vd = vj.parent
        data = load_segments(vd)
        mins = {}
        for t in data["takes"]:
            k = f"{t['lang']}/{t['register']}" + (" draft" if t.get("errors") else "")
            mins[k] = round(mins.get(k, 0) + t["measurements"]["duration"] / 60, 1)
        profiles = []
        if identities(vd).exists():
            for e in voice_identity.load(identities(vd))["voices"].values():
                profiles.append({"id": e["id"], "engine": e.get("engine"), "status": profile_status(e),
                                 "reference_sha256": e["reference"]["sha256"][:12]})
        out.append({"id": v["id"], "owner": v["owner"], "languages": v["languages"], "consent": v["consent"]["kind"],
                    "recorded_minutes": mins, "segments": len(data["segments"]), "profiles": profiles,
                    "linguistic_identity": {k: e["text"] for k, e in (v.get("linguistic_identity") or {}).items()},
                    "reviews": len(v.get("reviews") or [])})
    if a.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    if not out:
        print("no voices registered")
    for v in out:
        print(f"{v['id']}  owner {v['owner']}  consent {v['consent']}  languages {','.join(v['languages'])}  "
              f"segments {v['segments']}")
        for k, m in sorted(v["recorded_minutes"].items()):
            print(f"    recorded {k:24} {m} min")
        for p in v["profiles"]:
            print(f"    profile  {p['id']:48} {p['status']}")
        for k, t in sorted(v["linguistic_identity"].items()):
            print(f"    identity {k:4} {t[:100]}")
        if v["reviews"]:
            print(f"    reviews  {v['reviews']} listening note(s) in voice.json")
    return 0


# ------------------------------------------------------------------ listening notes and room checks

VERDICTS = ("preferred", "close", "less-like", "rejected", "note")


def cmd_note(a):
    """Keep what a listener heard, and who the voice is, in the voice's private record (never in the repository).
    identity: how the person speaks in a language (accent, origin, cadence) -- the yardstick every audition and
    pronunciation choice is judged against. review: a listening verdict on an engine, profile or session."""
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    v = read_json(vd / "voice.json")
    if a.lang and a.lang not in v["languages"]:
        raise Refused(f"{a.id} is registered for {v['languages']}, not {a.lang}")
    entry = {"at": now(), "text": a.text.strip()}
    if a.kind == "identity":
        key = a.lang or "all"
        ident = v.setdefault("linguistic_identity", {})
        if key in ident:
            v.setdefault("linguistic_identity_history", []).append({"lang": key, **ident[key]})
        ident[key] = entry
        print(f"{a.id}: linguistic identity ({key}) recorded")
    else:
        entry.update({k: getattr(a, k) for k in ("lang", "engine", "verdict", "session") if getattr(a, k)})
        v.setdefault("reviews", []).append(entry)
        print(f"{a.id}: review #{len(v['reviews'])} recorded" + (f" ({a.verdict})" if a.verdict else ""))
    write_json(vd / "voice.json", v)
    return 0


def identity_for(v, lang):
    ident = v.get("linguistic_identity") or {}
    return [ident[k]["text"] for k in ("all", lang) if k in ident]


BANDS = (("rumble (below 150 Hz)", "lowpass=f=150"), ("voice band (150 Hz-4 kHz)", "highpass=f=150,lowpass=f=4000"),
         ("hiss (above 4 kHz)", "highpass=f=4000"))


def band_rms(path, flt):
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-nostdin", "-i", path, "-af",
             f"{flt},astats=measure_perchannel=none", "-f", "null", "-"], check=False)
    m = re.findall(r"RMS level dB: (-?[0-9.]+|-inf)", r.stderr)
    return round(float(m[-1]), 1) if m and m[-1] != "-inf" else None


def cmd_mic_check(a):
    """Measure the room or the speaking level live from an input device for a few seconds; the capture is deleted
    at once. quiet: noise by band, to find rumble, hum or hiss before a session. speech: peaks and level, and the
    speech-to-noise margin the ingest check will see, measured against the last quiet run."""
    need_ffmpeg()
    if platform.system() != "Darwin":
        raise LabError("mic-check captures through AVFoundation (macOS); elsewhere record a test file and ingest it")
    cfg = load_config()
    state_file = Path(cfg["engine_home"]) / "mic-check.json"
    state = read_json(state_file) if state_file.exists() else {}
    with scratch_dir("vl-mic") as td:
        cap = Path(td) / "check.wav"
        r = run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "avfoundation", "-i", f":{a.device}", "-t",
                 str(a.seconds), "-ac", "1", "-ar", "48000", "-c:a", "pcm_s24le", "-fs", "64M", cap], check=False,
                timeout=a.seconds + 30)
        if r.returncode or not cap.exists():
            raise LabError(f"could not capture from input '{a.device}': {r.stderr.strip()[-300:]} "
                           "(name the device as System Settings > Sound lists it; allow microphone access)")
        lv = window_levels(cap)
        res = {"at": now(), "device": a.device, "mode": a.mode, "seconds": a.seconds,
               "bands": {name: band_rms(cap, f) for name, f in BANDS}, "peak_db": None}
        pk = peak_stats(cap)["peak_db"]
        res["peak_db"] = round(pk, 1) if pk is not None else None
        if a.mode == "quiet":
            res["noise_floor_db"] = round(pct(lv, 50), 1)
        else:
            res["speech_level_db"] = round(pct(lv, 95), 1)
    advice = []
    if a.mode == "quiet":
        b = res["bands"]
        rum, voice, hiss = b[BANDS[0][0]], b[BANDS[1][0]], b[BANDS[2][0]]
        if rum is not None and voice is not None and rum > voice + 4:
            advice.append("steady low rumble dominates: a spinning drive, fan, air conditioning or desk vibration; "
                          "move drives off the desk, isolate the mic stand, switch off what you can")
        if voice is not None and voice > -60:
            advice.append(f"noise in the voice band is {voice} dB (aim for -60 or lower)")
        if hiss is not None and hiss > -70:
            advice.append("audible hiss: the gain may be too high, or the interface is noisy")
        state["quiet"] = res
    else:
        quiet = state.get("quiet")
        if quiet and quiet.get("device") == a.device:
            res["snr_db"] = round(res["speech_level_db"] - quiet["noise_floor_db"], 1)
        pk = res["peak_db"]
        if pk is not None and pk > -0.5:
            advice.append(f"CLIPPING (peaks at {pk} dBFS): turn the gain down about a third, or move back a little")
        elif pk is not None and pk > -3:
            advice.append(f"peaks at {pk} dBFS: lower the gain a little (aim for -12 to -6)")
        elif pk is not None and pk < -18:
            advice.append(f"peaks at {pk} dBFS: raise the gain or move closer (aim for -12 to -6)")
        if res.get("snr_db") is not None and res["snr_db"] < 30:
            advice.append(f"speech is about {res['snr_db']} dB above the room (ingest rejects below 20; aim for 30+)")
        state["speech"] = res
    res["advice"] = advice
    write_json(state_file, state)
    if a.json:
        print(json.dumps(res, indent=2))
        return 0
    print(f"{a.mode} check, {a.seconds} s from '{a.device}' (capture discarded)")
    for name, val in res["bands"].items():
        print(f"  {name:28} {val} dB")
    print(f"  peak {res['peak_db']} dBFS" + (f", speech level {res['speech_level_db']} dB" if "speech_level_db" in res else
          f", noise floor {res['noise_floor_db']} dB") + (f", speech-to-noise {res['snr_db']} dB" if "snr_db" in res else ""))
    print("\n".join(f"  - {x}" for x in advice) or "  ready")
    return 0


# ------------------------------------------------------------------ engine broker

def engine_lock(cfg):
    p = Path(cfg["engine_home"]) / "engine.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        return None
    f.seek(0)
    f.truncate()
    f.write(f"{os.getpid()} {now()}\n")
    f.flush()
    return f


def fake_generate(items, sr=24000):
    """Test engine: a pitched tone burst per word with short gaps, so the pipeline is exercised without a model."""
    res = []
    for it in items:
        words = max(1, len(it["text"].split()))
        d = round(0.32 * words + 0.25, 2)
        if os.environ.get("SPLICE87_VOICE_LAB_FAKE_RUNAWAY"):  # test hook: a model that never stops
            d = 36000.0
        cap = it.get("max_audio_s") or max_audio_s(it["text"])
        if d > cap:  # same rule as the real worker: the take is refused before anything is written
            res.append({"id": it["id"], "ok": False, "out": it["out"],
                        "error": f"RuntimeError: runaway generation: more than {cap:g} s of audio for this text"})
            continue
        rnd = random.Random(it.get("seed", 0))
        freq = 140 + rnd.randint(0, 40)
        Path(it["out"]).parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
             f"sine=frequency={freq}:sample_rate={sr}:duration={d}", "-af",
             "volume=0.25,apulsator=hz=3:amount=0.9,adelay=120|120,apad=pad_dur=0.2", "-ac", "1", "-c:a", "pcm_s16le",
             it["out"]])
        res.append({"id": it["id"], "ok": True, "out": it["out"], "sample_rate": sr, "audio_s": d + 0.32,
                    "processing_s": 0.01, "rtf": 0.01})
    return {"ok": True, "items": res, "load_s": 0, "peak_memory_gb": 0, "family": "fake"}


LOAD_TIMEOUT_S = 2400             # the slowest load recorded from the disk image took 1,895 s
ENGINE_CORES = 2.0                # what a niced MLX worker keeps busy beside the GPU


def declared_peak_gb(spec):
    """What the host must be able to give an engine at its worst moment: its measured peak, never the smaller figure it
    settles at. The peak grows with the longest single clip, which is turned into sound in one step (`max_item_words`)."""
    return float(spec.get("start_peak_gb") or spec.get("memory_gb", 8))


@contextlib.contextmanager
def engine_admission(eng, spec, workdir, audio_s, cfg, wait_s=600):
    """A model load, admitted like every other heavy job on this host: room on the drive for the audio, then a
    reservation in the host resource broker for the engine's measured peak. The broker looks at memory pressure,
    swap-out rate and free memory now, and at what every other session reserved. There is no ceiling on swap already
    in use: swap left over from earlier work is not a reason to wait."""
    import resource_broker as RB
    workdir = Path(workdir)
    admit(workdir, max(0.05 * GiB, audio_s * SR * 3 * 4), cfg, "narration audio")      # raw, processed, assembled, spare
    if is_internal(workdir) and not cfg.get("allow_internal"):
        raise Refused(f"{workdir} is on the internal disk: generated voice goes to the production drive")
    try:
        with RB.reservation(f"voice-lab:{eng}", "heavy", cores=ENGINE_CORES, mem_gb=declared_peak_gb(spec),
                            wait_max=wait_s, command=f"voice_lab {eng} in {workdir}") as grant:
            deadline, need = time.time() + wait_s, float(spec.get("memory_gb", 8))
            while (available_memory_gb() or 0) < need:      # memory held by programs nobody reserved for
                if time.time() > deadline:
                    raise Refused(f"not enough free memory for {eng}: {available_memory_gb()} GB available, {need:g} GB "
                                  "needed. Close memory-heavy apps or wait for other jobs; nothing was generated")
                time.sleep(10)
            yield grant
    except RB.BrokerError as e:
        raise Refused(f"{eng} was not loaded: {e}. Nothing was generated") from e


def generate(cfg, eng, items, workdir, wait_s=600, extra=None, spec=None):
    """Run one engine job: admission (drive, host resource broker, one engine process at a time), a niced worker,
    results read back. The worker exits at the end of the job, which returns the model's memory to the system.
    `extra` adds worker options to the job (embed, probe); `spec` replaces the catalogue entry (a probe needs less)."""
    spec = spec or engine(eng)
    if not items and not extra:
        return {"ok": True, "items": []}
    if spec["family"] == "fake":
        for it in items:
            it.setdefault("max_audio_s", max_audio_s(it["text"]))
        out = fake_generate(items, spec["sample_rate"])
        failed = [i for i in out["items"] if not i.get("ok")]
        if failed:
            print(f"warning: {len(failed)} take(s) failed: {failed[0].get('error')}", file=sys.stderr)
        return out
    longest = max((len(i["text"].split()) for i in items), default=0)
    if spec.get("max_item_words") and longest > spec["max_item_words"]:
        raise Refused(f"one clip has {longest} words; {spec['max_item_words']} is the longest measured within the "
                      f"{declared_peak_gb(spec):g} GB {eng} reserves. Split it at a paragraph")
    if backend() != spec.get("environment"):
        raise Refused(f"{eng} needs the {spec.get('environment')} backend; this host offers {backend() or 'none'}")
    py = env_python(cfg, spec["environment"])
    if not py.exists():
        raise Refused(f"engine environment missing ({py}); run voice_lab.py setup --yes")
    if not model_cached(spec):
        raise Refused(f"{spec['model']}@{spec['revision'][:10]} is not downloaded; run voice_lab.py setup "
                      f"--engines {eng} --yes")
    if problem := model_problem(spec):
        raise Refused(f"{eng} cannot load: {problem}. Nothing was generated")
    deadline = time.time() + wait_s
    lock = engine_lock(cfg)
    while lock is None:
        if time.time() > deadline:
            raise Refused("another Voice Lab engine job holds the engine lock; one model runs at a time")
        time.sleep(5)
        lock = engine_lock(cfg)
    try:
        for it in items:  # a model that never stops talking is cut off, not left to fill the disk
            it.setdefault("max_audio_s", max_audio_s(it["text"]))
        workdir = Path(workdir)
        with engine_admission(eng, spec, workdir, sum(i["max_audio_s"] for i in items), cfg,
                              max(0, deadline - time.time())):
            workdir.mkdir(parents=True, exist_ok=True)
            job = workdir / "engine-job.json"
            res = workdir / "engine-result.json"
            res.unlink(missing_ok=True)      # an old result must never be read as this job's
            write_json(job, {"family": spec["family"], "model": spec["model"], "revision": spec["revision"],
                             "cache_limit_gb": spec.get("cache_limit_gb"), "items": items, **(extra or {})})
            env = {**os.environ, "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
                   "TOKENIZERS_PARALLELISM": "false"}
            env.pop("PYTHONPATH", None)
            t0 = time.time()
            r = guarded_run(["nice", "-n", "10", str(py), "-I", str(ASSETS / "worker_mlx.py"), str(job), str(res)],
                            env=env, timeout=max(LOAD_TIMEOUT_S, LOAD_TIMEOUT_S + 120 * len(items)))
        if not res.exists():
            raise LabError(f"engine worker failed (exit {r.returncode}): {r.stderr.strip()[-800:]}")
        out = read_json(res)
        out["wall_s"] = round(time.time() - t0, 2)
        peak = (out.get("footprint_gb") or {}).get("peak")
        if peak and peak > declared_peak_gb(spec) * 1.1:
            print(f"warning: {eng} peaked at {peak:g} GB but declares {declared_peak_gb(spec):g}: raise start_peak_gb in "
                  "assets/voice-lab/engines.json", file=sys.stderr)
        failed = [i for i in out["items"] if not i.get("ok")]
        if failed:
            print(f"warning: {len(failed)} take(s) failed: {failed[0].get('error')}", file=sys.stderr)
        return out
    finally:
        lock.close()


def max_audio_s(text):
    """Longest plausible reading of a chunk: about 0.4 s per word at a slow narration pace, times 2.5, plus room for
    pauses. A take that runs past it is a runaway generation and is stopped."""
    return round(max(12.0, len(text.split()) * 1.0 + 8.0), 1)


# ------------------------------------------------------------------ scripts and chunks

def parse_script(path):
    """Approved narration script -> {"title", "language", "scenes": [{"id", "title", "paragraphs": [{"id", "text",
    "direction", "pause_after_s"}]}]}. JSON (that shape) or Markdown: '## S01 Title' starts a scene, blank lines
    separate paragraphs, a line '[direction: reflective]' or '[pause: 1.5]' applies to the paragraph above it,
    'language: es' on its own line before the first scene sets the language."""
    p = Path(path)
    text = p.read_text()
    if p.suffix.lower() == ".json":
        data = json.loads(text)
        for sc in data["scenes"]:
            for i, para in enumerate(sc["paragraphs"], 1):
                para.setdefault("id", f"{sc['id']}.P{i}")
                if para.get("sentences"):
                    para["text"] = " ".join(plain_text(x["text"]) for x in para["sentences"])
        data.setdefault("language", "en")
        return data
    data = {"title": "", "language": "en", "scenes": []}
    scene, buf = None, []

    def flush():
        nonlocal buf
        body = " ".join(x.strip() for x in buf).strip()
        buf = []
        if body:
            if scene is None:
                raise LabError("text before the first '## <scene id> <title>' heading")
            scene["paragraphs"].append({"id": f"{scene['id']}.P{len(scene['paragraphs']) + 1}", "text": body})
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("<!--") or (s.startswith(">") and not scene):
            continue
        if s.startswith("# ") and not data["title"]:
            data["title"] = s[2:].strip()
            continue
        m = re.match(r"^language:\s*(\w+)$", s, re.I)
        if m and not data["scenes"]:
            data["language"] = m.group(1).lower()
            continue
        m = re.match(r"^##\s+(\S+)\s*[—–:-]?\s*(.*)$", s)
        if m:
            flush()
            scene = {"id": m.group(1), "title": m.group(2).strip(), "paragraphs": []}
            data["scenes"].append(scene)
            continue
        m = re.match(r"^\[(direction|pause|profile):\s*([^\]]+)\]$", s, re.I)
        if m:
            flush()
            if not scene or not scene["paragraphs"]:
                raise LabError(f"'{s}' must follow a paragraph")
            key = m.group(1).lower()
            val = m.group(2).strip()
            scene["paragraphs"][-1]["pause_after_s" if key == "pause" else "direction"] = (
                float(val) if key == "pause" else val.lower())
            continue
        if not s:
            flush()
        else:
            buf.append(s)
    flush()
    if not data["scenes"]:
        raise LabError("no scenes found ('## S01 Title' headings)")
    return data


SENT = re.compile(r"(?<=[.!?…])[\"'”’)*]*\s+(?=[\"'“‘(¿¡*A-ZÁÉÍÓÚÑ0-9])")
EMPH = re.compile(r"\*([^*\n]+)\*")
EMPHASIS_STYLES = ("caps", "none")


def plain_text(text):
    """Performance markup removed: what subtitles, transcripts and checks read ("*You* do." -> "You do.")."""
    return EMPH.sub(r"\1", text)


def engine_text(text, style="caps"):
    """What the engine reads. The engines take no stress marks, so '*word*' becomes the word in capitals (the
    measured way to move the stress, see references/voice-lab.md) or, with style 'none', the plain word."""
    if style == "caps":
        return EMPH.sub(lambda m: m.group(1).upper(), text)
    return plain_text(text)


def chunks_of(text, max_words=38):
    """Sentences grouped into chunks of at most max_words: short enough to avoid long-form drift, long enough to keep
    the paragraph's intonation."""
    sents = [s.strip() for s in SENT.split(text.strip()) if s.strip()]
    out, cur = [], []
    for s in sents:
        if cur and len(" ".join(cur + [s]).split()) > max_words:
            out.append(" ".join(cur))
            cur = []
        cur.append(s)
    if cur:
        out.append(" ".join(cur))
    return out


# ------------------------------------------------------------------ pronunciation lexicon

def load_lexicon(vd, lang, extra=None):
    """Respellings applied to the text sent to the engine (never to subtitles or transcripts): the voice's own
    lexicon (<voice>/lexicon.json, {"en": {"Term": "respelling"}}) overlaid by a production's (--lexicon F, the same
    shape or a flat {"Term": "respelling"} for the script's language)."""
    lex = {}
    p = Path(vd) / "lexicon.json"
    if p.exists():
        lex.update(read_json(p).get(lang, {}))
    if extra:
        data = read_json(extra)
        if isinstance(data.get(lang), dict):
            lex.update(data[lang])
        else:
            lex.update({k: v for k, v in data.items() if isinstance(v, str)})
    return lex


def apply_lexicon(text, lex):
    for term in sorted(lex, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(term)}(?![\w-])", lex[term], text)
    return text


def cmd_lexicon(a):
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    p = vd / "lexicon.json"
    data = read_json(p) if p.exists() else {}
    cur = data.setdefault(a.lang, {})
    for item in a.set or []:
        if "=" not in item:
            raise LabError(f"--set {item!r} must be TERM=respelling")
        k, v = item.split("=", 1)
        cur[k.strip()] = v.strip()
    for k in a.remove or []:
        cur.pop(k, None)
    if a.set or a.remove:
        write_json(p, data)
    for k, v in sorted(cur.items()):
        print(f"{k} -> {v}")
    if not cur:
        print(f"no {a.lang} entries")
    return 0


# ------------------------------------------------------------------ narration sessions

def process_take(raw, out):
    """Per take: 60 Hz high-pass, edges trimmed to the signal with 80 ms kept (breaths stay), 48 kHz 24-bit. No
    compression, no noise reduction; loudness is one static gain on the assembled scene."""
    af = ("highpass=f=60,silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.08,areverse,"
          "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.12,areverse")
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", raw, "-ac", "1", "-af", af, "-ar", str(SR), "-c:a",
         "pcm_s24le", out])
    if duration(out) < 0.2:           # trimmed to nothing: keep the untrimmed take, flagged by QA
        run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", raw, "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s24le",
             out])


def to48(raw, out):
    run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", raw, "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s24le", out])


def concat(parts, out, gain_db=0.0):
    """parts: [(file or None, seconds)] -> 48 kHz 24-bit mono WAV; None is silence of that length."""
    with scratch_dir("vl-cat") as tmp:
        lst = Path(tmp) / "list.txt"
        lines = []
        for i, (f, secs) in enumerate(parts):
            if f is None:
                if secs <= 0:
                    continue
                f = Path(tmp) / f"sil{i}.wav"
                run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "lavfi", "-i",
                     f"anullsrc=r={SR}:cl=mono", "-t", f"{secs:.3f}", "-c:a", "pcm_s24le", f])
            lines.append(f"file '{str(f).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'")
        lst.write_text("\n".join(lines) + "\n")
        af = ["-af", f"volume={gain_db}dB"] if gain_db else []
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", lst, *af, "-ac", "1",
             "-ar", str(SR), "-c:a", "pcm_s24le", out])


def session_paths(sd):
    sd = Path(sd)
    return {"session": sd / "session.json", "raw": sd / "takes" / "raw", "proc": sd / "takes" / "processed",
            "work": sd / ".work"}


def selected(chunk):
    take = next((t for t in chunk["takes"] if t["take"] == chunk["selected"]), None)
    if not take:
        raise LabError(f"chunk {chunk['id']}: selected take {chunk['selected']} missing")
    return take


def make_items(sess, vd, chunk_list, takes, seed_base):
    items = []
    for c in chunk_list:
        prof = sess["profiles"][c["profile"]]
        for n in range(takes):
            k = len(c["takes"]) + n + 1
            tid = f"t{k}"
            seed = seed_base + k * 7919 + sum(map(ord, c["id"]))
            items.append({"id": f"{c['id']}.{tid}", "chunk": c["id"], "take": tid,
                          "text": apply_lexicon(c.get("engine_text") or c["text"], sess.get("lexicon", {})),
                          "lang": sess["language"], "ref_audio": str(vd / prof["reference"]),
                          "ref_text": prof["transcript"], "seed": seed, "params": prof["params"],
                          "out": str(Path(sess["_dir"]) / "takes" / "raw" / f"{c['id']}.{tid}.wav")})
    return items


def absorb(sess, items, result):
    by = {c["id"]: c for sc in sess["scenes"] for p in sc["paragraphs"] for c in p["chunks"]}
    stats = {i["id"]: i for i in result.get("items", [])}
    for it in items:
        st = stats.get(it["id"], {})
        if not st.get("ok"):
            continue
        proc = Path(sess["_dir"]) / "takes" / "processed" / f"{it['chunk']}.{it['take']}.wav"
        proc.parent.mkdir(parents=True, exist_ok=True)
        process_take(it["out"], proc)
        c = by[it["chunk"]]
        c["takes"].append({"take": it["take"], "seed": it["seed"], "raw": str(Path(it["out"]).relative_to(sess["_dir"])),
                           "processed": str(proc.relative_to(sess["_dir"])), "raw_sha256": sha256(it["out"]),
                           "audio_s": st.get("audio_s"), "processing_s": st.get("processing_s"),
                           "rtf": st.get("rtf"), "profile": c["profile"], "at": now()})
        c["selected"] = it["take"]
    sess.setdefault("runs", []).append({"at": now(), "engine": sess["engine"], "takes": len(items),
                                        "ok": sum(1 for i in result.get("items", []) if i.get("ok")),
                                        "load_s": result.get("load_s"), "wall_s": result.get("wall_s"),
                                        "peak_memory_gb": result.get("peak_memory_gb")})


def save_session(sess):
    d = sess.pop("_dir")
    write_json(Path(d) / "session.json", sess)
    sess["_dir"] = d


def load_session(sd):
    p = Path(sd) / "session.json"
    if not p.exists():
        raise LabError(f"{sd}: not a Voice Lab narration session (no session.json)")
    s = read_json(p)
    s["_dir"] = str(Path(sd).resolve())
    return s


def srt_time(t):
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def sub_lines(text, width=42):
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return [" \n".join(lines[i:i + 2]).replace(" \n", "\n") for i in range(0, len(lines), 2)]


def cues_for(text, start, end):
    """Split a chunk's text into subtitle cues (2 lines x 42 chars), time shared by character count."""
    blocks = sub_lines(text)
    total = sum(len(b) for b in blocks) or 1
    t, out = start, []
    for b in blocks:
        d = (end - start) * len(b) / total
        out.append({"start": round(t, 3), "end": round(t + d, 3), "text": b})
        t += d
    return out


def write_subs(cues, srt, vtt):
    srt.write_text("".join(f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['text']}\n\n"
                           for i, c in enumerate(cues, 1)))
    vtt.write_text("WEBVTT\n\n" + "".join(f"{srt_time(c['start']).replace(',', '.')} --> "
                                          f"{srt_time(c['end']).replace(',', '.')}\n{c['text']}\n\n" for c in cues))


def assemble(sess):
    """Rebuild paragraphs, scenes and master (raw and processed), transcripts and subtitles from the selected takes.
    Processed: trimmed takes, one static gain per scene to -20 LUFS (true peak <= -2 dBTP). Raw: untrimmed engine
    takes at 48 kHz with the same gaps, no gain (timings differ slightly from processed; transcripts follow
    processed)."""
    d = Path(sess["_dir"])
    pause_scale = sess.get("pause_scale", 1.0)
    gap_chunk, gap_para, head, tail, gap_scene = (0.28 * pause_scale, 0.75 * pause_scale, 0.5, 1.0,
                                                   sess.get("scene_gap_s", 2.0))
    for kind in ("raw", "processed"):
        (d / "paragraphs" / kind).mkdir(parents=True, exist_ok=True)
        (d / "scenes" / kind).mkdir(parents=True, exist_ok=True)
        (d / "master").mkdir(parents=True, exist_ok=True)
    transcript, master_parts, master_raw_parts, all_cues, t_master = [], [], [], [], 0.0
    work = d / ".work"
    work.mkdir(exist_ok=True)
    for si, sc in enumerate(sess["scenes"]):
        parts, raw_parts, t, scene_cues, scene_tr = [(None, head)], [(None, head)], head, [], []
        for pi, p in enumerate(sc["paragraphs"]):
            p_parts, p_raw, p_start = [], [], t
            for ci, c in enumerate(p["chunks"]):
                tk = selected(c)
                f, rawf = d / tk["processed"], work / f"{c['id']}.{tk['take']}.raw48.wav"
                if not rawf.exists():
                    to48(d / tk["raw"], rawf)
                dur = duration(f)
                p_parts.append((f, dur))
                p_raw.append((rawf, duration(rawf)))
                cues = cues_for(c["text"], t, t + dur)
                scene_cues += cues
                scene_tr.append({"chunk": c["id"], "paragraph": p["id"], "start": round(t, 3), "end": round(t + dur, 3),
                                 "take": tk["take"], "text": c["text"]})
                t += dur
                if ci < len(p["chunks"]) - 1:
                    g = c.get("pause_after_s")
                    g = gap_chunk if g is None else float(g)
                    p_parts.append((None, g))
                    p_raw.append((None, g))
                    t += g
            concat(p_parts, d / "paragraphs" / "processed" / f"{p['id']}.wav")
            concat(p_raw, d / "paragraphs" / "raw" / f"{p['id']}.wav")
            parts += p_parts
            raw_parts += p_raw
            p["start_in_scene"], p["end_in_scene"] = round(p_start, 3), round(t, 3)
            explicit = p.get("pause_after_s")
            pause = (float(explicit) if explicit is not None else gap_para) if p is not sc["paragraphs"][-1] else 0.0
            if pause:
                parts.append((None, pause))
                raw_parts.append((None, pause))
                t += pause
        parts.append((None, tail))
        raw_parts.append((None, tail))
        unlev = work / f"{sc['id']}.unlevelled.wav"
        concat(parts, unlev)
        meas = loudness(unlev)
        gain = static_gain_db(meas)
        sc_proc = d / "scenes" / "processed" / f"{sc['id']}.wav"
        concat([(unlev, 0)], sc_proc, gain_db=gain)
        concat(raw_parts, d / "scenes" / "raw" / f"{sc['id']}.wav")
        sc_dur = duration(sc_proc)
        sc.update(duration_s=round(sc_dur, 3), gain_db=gain, start_in_master=round(t_master, 3))
        write_subs(scene_cues, d / "scenes" / "processed" / f"{sc['id']}.srt",
                   d / "scenes" / "processed" / f"{sc['id']}.vtt")
        for x in scene_tr:
            transcript.append({**x, "scene": sc["id"], "scene_start": x["start"], "scene_end": x["end"],
                               "start": round(t_master + x["start"], 3), "end": round(t_master + x["end"], 3)})
        all_cues += [{**c, "start": round(c["start"] + t_master, 3), "end": round(c["end"] + t_master, 3)}
                     for c in scene_cues]
        master_parts.append((sc_proc, sc_dur))
        master_raw_parts.append((d / "scenes" / "raw" / f"{sc['id']}.wav", 0))
        t_master += sc_dur
        if si < len(sess["scenes"]) - 1:
            master_parts.append((None, gap_scene))
            master_raw_parts.append((None, gap_scene))
            t_master += gap_scene
    name = sess["name"]
    concat(master_parts, d / "master" / f"{name}_narration_processed.wav")
    concat(master_raw_parts, d / "master" / f"{name}_narration_raw.wav")
    write_subs(all_cues, d / "master" / f"{name}_narration.srt", d / "master" / f"{name}_narration.vtt")
    write_json(d / "transcript.json", {"schema": "splice87.narration-transcript/1", "name": name,
                                       "timebase": "seconds from the start of the processed master",
                                       "chunks": transcript})
    (d / "transcript.txt").write_text("".join(f"[{srt_time(x['start'])}] {x['paragraph']}  {x['text']}\n"
                                              for x in transcript))
    sess["master"] = {"processed": f"master/{name}_narration_processed.wav", "raw": f"master/{name}_narration_raw.wav",
                      "duration_s": round(duration(d / "master" / f"{name}_narration_processed.wav"), 3),
                      "loudness": loudness(d / "master" / f"{name}_narration_processed.wav"),
                      "sha256": sha256(d / "master" / f"{name}_narration_processed.wav"), "assembled": now()}


def qa(sess, paragraph_ids=None):
    """Measurements per paragraph: voice_screen proxies plus, when whisper.cpp is present, the word error rate of a
    local transcription against the script. Measurements, not listening."""
    d = Path(sess["_dir"])
    results = sess.get("qa", {})
    for sc in sess["scenes"]:
        for p in sc["paragraphs"]:
            if paragraph_ids and p["id"] not in paragraph_ids:
                continue
            f = d / "paragraphs" / "processed" / f"{p['id']}.wav"
            take = {"id": p["id"], "file": str(f), "script": p["text"]}
            segs = transcribe(f, sess["language"]) if sess.get("asr", True) else None
            if segs is not None:
                take["transcript_text"] = " ".join(s["text"] for s in segs)
            try:
                r = voice_screen.screen_take(take)
                results[p["id"]] = {k: r.get(k) for k in ("duration_s", "integrated_lufs", "true_peak_dbtp", "wer",
                                                          "syllables_per_s", "pause_max_s", "flags", "transcript",
                                                          "substitutions", "deletions", "insertions")}
            except Exception as e:      # noqa: BLE001 - QA reports, never blocks assembly
                results[p["id"]] = {"error": str(e)}
    sess["qa"] = results
    flagged = {k: v.get("flags") for k, v in results.items() if v.get("flags")}
    return flagged


def segment_profile(vd, segment_id, base, spec):
    """A one-off reference for a sentence: one of the voice's own clean segments, with the register profile's
    parameters. Only segments of takes that passed the checks; the clip is converted once into
    <voice>/refs/segments/ and reused."""
    seg = next((x for x in load_segments(vd)["segments"] if x["id"] == segment_id), None)
    if not seg:
        raise LabError(f"no segment {segment_id}")
    if rejected_source(vd, segment_id):
        raise Refused(f"segment {segment_id} comes from a recording that failed the checks: not a reference")
    ref = vd / "refs" / "segments" / f"{segment_id}.{spec['sample_rate']}.wav"
    if not ref.exists():
        ref.parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", vd / seg["file"], "-ac", "1", "-ar",
             str(spec["sample_rate"]), "-c:a", "pcm_s16le", "-fs", "20M", ref])
    return {"id": f"{base['id']}@{segment_id}", "reference": str(ref.relative_to(vd)), "transcript": seg["text"],
            "params": dict(base["params"]), "reference_sha256": sha256(ref), "approved": False,
            "reference_segment": segment_id, "base_profile": base["id"]}


def build_profiles(vd, vid, names, lang, eng):
    out = {}
    for name in names:
        pid = profile_id(vid, name, lang, eng)
        e = get_profile(vd, pid)
        if e is None:
            raise Refused(f"no profile {pid}: build it with voice_lab.py clone --id {vid} --profile {name} "
                          f"--lang {lang} --engine {eng}")
        chk = voice_identity.check(identities(vd), e)
        if not chk["ok"]:
            raise Refused(f"profile {pid}: reference {chk['problem']} ({chk['path']})")
        params = {k: v for k, v in (e.get("params") or {}).items()
                  if k not in ("language", "profile", "source_segment", "reference_register", "register_fallback")}
        ref = voice_identity.resolve(identities(vd), e["reference"]["path"]).resolve()
        out[name] = {"id": pid, "reference": str(ref.relative_to(vd.resolve())),
                     "transcript": e["reference"]["transcript"], "params": params,
                     "reference_sha256": e["reference"]["sha256"], "approved": profile_status(e) == "approved"}
    return out


def cmd_narrate(a):
    need_ffmpeg()
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    script = parse_script(a.script)
    lang = a.lang or script.get("language", "en")
    eng = a.engine or engines_catalogue()["default_engine"]
    spec = engine(eng)
    out = Path(a.out).expanduser()
    check_private_location(out, cfg, "session folder")
    if (out / "session.json").exists():
        raise LabError(f"{out} already holds a session; use regenerate, or a new --out")
    words = sum(len(p["text"].split()) for sc in script["scenes"] for p in sc["paragraphs"])
    est_s = words / 2.4 * (1 + a.takes)
    admit(out, est_s * 144000 * 5, cfg, "narration")
    used = {p.get("direction") for sc in script["scenes"] for p in sc["paragraphs"]}
    used |= {x.get("direction") for sc in script["scenes"] for p in sc["paragraphs"] for x in p.get("sentences") or []}
    extra = sorted(x for x in used if x and x in REGISTERS and x != a.profile)
    names = [a.profile] + [x for x in extra if get_profile(vd, profile_id(a.id, x, lang, eng))]
    missing_dir = sorted(x for x in extra if x not in names)
    profiles = build_profiles(vd, a.id, names, lang, eng)
    if not profiles[a.profile]["approved"]:
        print(f"note: profile {profiles[a.profile]['id']} is not approved yet: this narration is an audition, not a "
              "deliverable", file=sys.stderr)
    out.mkdir(parents=True, exist_ok=True)
    name = slug(a.name or script.get("title") or out.name)[:60] or "narration"
    sess = {"schema": "splice87.narration-session/1", "_dir": str(out.resolve()), "name": name, "voice": a.id,
            "engine": eng, "model": spec["model"], "revision": spec["revision"], "language": lang,
            "profile": a.profile, "profiles": profiles, "pause_scale": profile_spec(a.profile).get("pause_scale", 1),
            "script": {"file": str(Path(a.script).resolve()), "sha256": sha256(a.script), "title": script.get("title")},
            "created": now(), "host": host_info(), "asr": not a.no_asr, "scenes": [],
            "lexicon": load_lexicon(vd, lang, a.lexicon), "emphasis": a.emphasis}

    def unit_profile(direction, reference):
        reg = direction if direction in names else a.profile
        if not reference:
            return reg
        key = f"{reg}@{reference}"
        if key not in profiles:
            profiles[key] = segment_profile(vd, reference, profiles[reg], spec)
        return key

    for sc in script["scenes"]:
        s2 = {"id": sc["id"], "title": sc.get("title", ""), "paragraphs": []}
        for p in sc["paragraphs"]:
            if p.get("sentences"):     # performance script: one generation unit per sentence, each with its own
                chunks = []            # register, reference clip and pause
                for i, x in enumerate(p["sentences"], 1):
                    prof = unit_profile(x.get("direction") or p.get("direction"), x.get("reference") or p.get("reference"))
                    chunks.append({"id": f"{p['id']}.s{i}", "text": plain_text(x["text"]),
                                   "engine_text": engine_text(x["text"], a.emphasis), "profile": prof,
                                   "pause_after_s": x.get("pause_after_s"), "takes": [], "selected": None})
            else:
                prof = unit_profile(p.get("direction"), p.get("reference"))
                chunks = [{"id": f"{p['id']}.c{i}", "text": plain_text(t), "engine_text": engine_text(t, a.emphasis),
                           "profile": prof, "takes": [], "selected": None}
                          for i, t in enumerate(chunks_of(p["text"], a.max_words), 1)]
            s2["paragraphs"].append({"id": p["id"], "text": p["text"], "direction": p.get("direction"),
                                     "pause_after_s": p.get("pause_after_s"), "chunks": chunks})
        sess["scenes"].append(s2)
    if missing_dir:
        print(f"note: directions without their own profile use {a.profile}: {', '.join(missing_dir)}",
              file=sys.stderr)
    chunk_list = [c for sc in sess["scenes"] for p in sc["paragraphs"] for c in p["chunks"]]
    items = make_items(sess, vd, chunk_list, a.takes, a.seed)
    print(f"narrating {len(chunk_list)} chunk(s) x {a.takes} take(s) with {eng} ({spec['model']})")
    result = generate(cfg, eng, items, out / ".work")
    absorb(sess, items, result)
    missing = [c["id"] for c in chunk_list if not c["takes"]]
    if missing:
        save_session(sess)
        raise LabError(f"no audio for {len(missing)} chunk(s) ({missing[:3]}...): see .work/engine-result.json")
    assemble(sess)
    flagged = qa(sess)
    save_session(sess)
    report(sess, flagged)
    return 0


def report(sess, flagged):
    d = Path(sess["_dir"])
    m = sess["master"]
    print(f"master   {d / m['processed']}  ({m['duration_s'] / 60:.1f} min, {m['loudness']['integrated_lufs']} LUFS, "
          f"{m['loudness']['true_peak_db']} dBTP)")
    print(f"raw      {d / m['raw']}")
    print(f"subs     {d / 'master' / (sess['name'] + '_narration.srt')}")
    print(f"scenes   {d / 'scenes' / 'processed'}  ({len(sess['scenes'])})")
    last = sess["runs"][-1]
    print(f"engine   {sess['engine']}: {last['ok']}/{last['takes']} takes, load {last.get('load_s')} s, wall "
          f"{last.get('wall_s')} s, peak {last.get('peak_memory_gb')} GB")
    print("QA (measurements, not listening):")
    if flagged:
        for k, v in flagged.items():
            print(f"  {k}: {', '.join(v)}")
    else:
        print("  no flags")
    print("Listen before anything else. Regenerate a paragraph with: voice_lab.py regenerate --session "
          f"{d} --para <ID>")


def cmd_regenerate(a):
    cfg = load_config()
    sess = load_session(a.session)
    vd = voice_dir(cfg, sess["voice"])
    para = next((p for sc in sess["scenes"] for p in sc["paragraphs"] if p["id"] == a.para), None)
    if not para:
        raise LabError(f"no paragraph {a.para} in this session")
    if a.select:
        for c in para["chunks"]:
            if not any(t["take"] == a.select for t in c["takes"]):
                raise LabError(f"{c['id']} has no take {a.select}")
            c["selected"] = a.select
        print(f"{a.para}: selected {a.select}")
    else:
        if a.profile:
            if a.profile not in sess["profiles"]:
                sess["profiles"].update(build_profiles(vd, sess["voice"], [a.profile], sess["language"],
                                                       sess["engine"]))
            for c in para["chunks"]:
                c["profile"] = a.profile
        items = make_items(sess, vd, para["chunks"], a.takes, a.seed if a.seed is not None
                           else random.randint(1, 10 ** 6))
        result = generate(cfg, sess["engine"], items, Path(sess["_dir"]) / ".work")
        absorb(sess, items, result)
        print(f"{a.para}: {len(items)} new take(s); the newest is selected (choose another with --select tN)")
    assemble(sess)
    flagged = qa(sess, {a.para})
    save_session(sess)
    report(sess, {k: v for k, v in flagged.items() if k == a.para})
    return 0


def cmd_export(a):
    need_ffmpeg()
    cfg = load_config()
    sess = load_session(a.session)
    d = Path(sess["_dir"])
    to = Path(a.to).expanduser()
    check_private_location(to, cfg, "export folder")
    name = slug(a.name or sess["name"])
    admit(to, sum(f.stat().st_size for f in (d / "scenes" / "processed").glob("*.wav") if not f.name.startswith("._")) * 3, cfg, "export")
    (to / "scenes").mkdir(parents=True, exist_ok=True)
    (to / "raw").mkdir(exist_ok=True)
    files = []
    for sc in sess["scenes"]:
        for kind, folder in (("processed", to / "scenes"), ("raw", to / "raw")):
            dst = folder / f"{name}_{sc['id']}_{'VO' if kind == 'processed' else 'VO-raw'}.wav"
            copy_media(d / "scenes" / kind / f"{sc['id']}.wav", dst)
            files.append(dst)
        copy_media(d / "scenes" / "processed" / f"{sc['id']}.srt", to / "scenes" / f"{name}_{sc['id']}_VO.srt")
    m = sess["master"]
    for src, dst in ((d / m["processed"], to / f"{name}_VO_master.wav"), (d / m["raw"], to / "raw" /
                                                                          f"{name}_VO_master-raw.wav")):
        copy_media(src, dst)
        files.append(dst)
    for ext in ("srt", "vtt"):
        copy_media(d / "master" / f"{sess['name']}_narration.{ext}", to / f"{name}_VO_master.{ext}")
    copy_media(d / "transcript.json", to / f"{name}_VO_transcript.json")
    copy_media(d / "transcript.txt", to / f"{name}_VO_transcript.txt")
    bad = []
    for f in files:
        p = probe(f)
        if p["codec"] != "pcm_s24le" or p["sample_rate"] != SR or p["channels"] != 1:
            bad.append(f"{f.name}: {p}")
    if bad:
        raise LabError("export verification failed:\n  " + "\n  ".join(bad))
    meta = {"schema": "splice87.narration-export/1", "exported": now(), "session": str(d), "voice": sess["voice"],
            "engine": sess["engine"], "model": sess["model"], "revision": sess["revision"],
            "profiles": {k: {"id": v["id"], "reference_sha256": v["reference_sha256"], "approved": v["approved"]}
                         for k, v in sess["profiles"].items()},
            "format": "WAV PCM 24-bit, 48 kHz, mono", "processed_level": "scene-level static gain to -20 LUFS, "
            "true peak <= -2 dBTP; no compression", "synthetic_voice": True,
            "scenes": [{"id": sc["id"], "title": sc["title"], "file": f"scenes/{name}_{sc['id']}_VO.wav",
                        "duration_s": sc["duration_s"], "start_in_master": sc["start_in_master"]}
                       for sc in sess["scenes"]],
            "files": {str(f.relative_to(to)): sha256(f) for f in files}}
    write_json(to / f"{name}_VO_metadata.json", meta)
    (to / "PREMIERE-IMPORT.md").write_text(
        f"# {name}: narration for Premiere Pro\n\n"
        "All WAV files are PCM 24-bit, 48 kHz, mono, verified with ffprobe on export.\n\n"
        f"- `{name}_VO_master.wav`: the whole narration with scene gaps; `{name}_VO_master.srt` matches it.\n"
        "- `scenes/`: one WAV per scene (place each at its scene; `*_VO.srt` per scene). Start times in the master "
        f"are in `{name}_VO_metadata.json`.\n"
        "- `raw/`: untrimmed, unlevelled engine output with the same gaps, for comparison or a different treatment.\n"
        "- Import: File > Import, put the narration on its own dialogue track and lock it before cutting picture.\n"
        "  Captions: File > Import the .srt, or Captions > Import.\n\n"
        "This is a synthetic voice made with its owner's consent. Keep the disclosure the production decides on.\n")
    print(f"exported {len(files)} WAV file(s), subtitles, transcript and metadata to {to} (48 kHz PCM, verified)")
    return 0


def cmd_approve(a):
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    pid = profile_id(a.id, a.profile, a.lang, a.engine)
    e = get_profile(vd, pid)
    seg = ((e or {}).get("params") or {}).get("source_segment")
    if seg and rejected_source(vd, seg):
        raise Refused(f"{pid} was built from a recording that failed the checks ({'; '.join(rejected_source(vd, seg))}): "
                      "re-record it, ingest the new take, clone again, then approve")
    rc = voice_identity.main(["approve", "--registry", str(identities(vd)), "--id", pid, "--by", a.by, "--scope",
                              a.scope] + (["--note", a.note] if a.note else []))
    if rc == 0:
        v = read_json(vd / "voice.json")
        v["status"] = "approved-profile"
        v.setdefault("approved_profiles", [])
        if pid not in v["approved_profiles"]:
            v["approved_profiles"].append(pid)
        write_json(vd / "voice.json", v)
    return rc


def cmd_archive(a):
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    dest_root = Path(a.to or cfg.get("archive") or "")
    if not str(dest_root):
        raise LabError("no archive configured (init --archive DIR or --to DIR)")
    check_volume_present(dest_root)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = dest_root / a.id / stamp
    files = [p for p in vd.rglob("*") if p.is_file() and not p.name.startswith("._") and ".work" not in p.parts]
    admit(dest_root, sum(p.stat().st_size for p in files), cfg, "archive")
    manifest = {}
    for p in files:
        rel = p.relative_to(vd)
        t = dest / rel
        t.parent.mkdir(parents=True, exist_ok=True)
        copy_media(p, t)
        src_h, dst_h = sha256(p), sha256(t)
        if src_h != dst_h:
            raise LabError(f"archive verification failed for {rel}")
        manifest[str(rel)] = {"sha256": src_h, "bytes": p.stat().st_size}
    write_json(dest / "ARCHIVE-MANIFEST.json", {"schema": "splice87.voice-archive/1", "voice": a.id, "at": now(),
                                                "source": str(vd), "files": manifest})
    print(f"archived {len(manifest)} file(s) of {a.id} to {dest} (copied and verified by SHA-256; the library copy "
          "is kept)")
    return 0


# ------------------------------------------------------------------ auditions

def default_sides():
    return read_json(ASSETS / "audition-sides.json")


def cmd_audition(a):
    need_ffmpeg()
    cfg = load_config()
    vd = voice_dir(cfg, a.id)
    voice = read_json(vd / "voice.json")
    lang = a.lang or voice["languages"][0]
    engines_ = a.engines.split(",") if a.engines else [engines_catalogue()["default_engine"]]
    profiles = a.profiles.split(",") if a.profiles else ["natural"]
    sides = (read_json(a.sides) if a.sides else default_sides())[lang]
    lex = load_lexicon(vd, lang)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = Path(a.out).expanduser() if a.out else (Path(cfg.get("sessions") or library(cfg)) / "auditions" /
                                                    f"{a.id}-{lang}-{stamp}")
    check_private_location(out, cfg, "audition folder")
    admit(out, 400e6, cfg, "audition")
    (out / "takes").mkdir(parents=True, exist_ok=True)
    rnd = random.Random(a.seed)
    entries, metrics = [], {}
    for eng in engines_:
        spec = engine(eng)
        items = []
        for prof in profiles:
            pid = profile_id(a.id, prof, lang, eng)
            e = get_profile(vd, pid)
            if e is None:
                print(f"skip {pid}: no profile (voice_lab.py clone --id {a.id} --profile {prof} --lang {lang} "
                      f"--engine {eng})", file=sys.stderr)
                continue
            p = build_profiles(vd, a.id, [prof], lang, eng)[prof]
            for side in sides:
                for t in range(1, a.takes + 1):
                    items.append({"id": f"{eng}.{prof}.{side['id']}.t{t}", "text": apply_lexicon(side["text"], lex),
                                  "lang": lang,
                                  "ref_audio": str(vd / p["reference"]), "ref_text": p["transcript"],
                                  "seed": a.seed + t * 101, "params": p["params"],
                                  "out": str(out / ".work" / f"{eng}.{prof}.{side['id']}.t{t}.wav"),
                                  "_meta": {"engine": eng, "profile": prof, "side": side["id"], "take": t,
                                            "reference": str(vd / p["reference"])}})
        if not items:
            continue
        res = generate(cfg, eng, [{k: v for k, v in i.items() if k != "_meta"} for i in items], out / ".work" / eng)
        metrics[eng] = {k: res.get(k) for k in ("load_s", "wall_s", "peak_memory_gb")}
        rtfs = [i.get("rtf") for i in res.get("items", []) if i.get("rtf")]
        metrics[eng]["mean_rtf"] = round(sum(rtfs) / len(rtfs), 3) if rtfs else None
        metrics[eng]["model"] = f"{spec['model']}@{spec['revision'][:10]}"
        ok = {i["id"] for i in res.get("items", []) if i.get("ok")}
        for it in items:
            if it["id"] in ok:
                entries.append({**it["_meta"], "raw": it["out"],
                                "text": next(s["text"] for s in sides if s["id"] == it["_meta"]["side"])})
    real = [s for s in load_segments(vd)["segments"] if s["lang"] == lang]
    used_refs = set()
    for f in (x for x in vd.joinpath("refs").glob("*.wav") if not x.name.startswith("._")):
        used_refs.add(f.name)
    controls = [s for s in real if 4 <= s["duration"] <= 15][:2]
    for s in controls:
        entries.append({"engine": "recorded", "profile": s["register"], "side": "control", "take": 1,
                        "raw": str(vd / s["file"]), "text": s["text"]})
    labels = [f"{chr(65 + i // 26) if i >= 26 else ''}{chr(65 + i % 26)}" for i in range(len(entries))]
    rnd.shuffle(labels)
    key = {}
    for e, lab in zip(entries, labels):
        dst = out / "takes" / f"{lab}.wav"
        run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", e["raw"], "-ac", "1", "-ar", str(SR), "-af",
             "loudnorm=I=-20:TP=-2:LRA=20:linear=true", "-c:a", "pcm_s24le", dst])
        e["label"] = lab
        e["file"] = f"takes/{lab}.wav"
        key[lab] = {k: e[k] for k in ("engine", "profile", "side", "take")}
    write_json(out / ".key.json", {"note": "Unblinding key. Open only after the listening notes are written.",
                                   "labels": key})
    write_json(out / "metrics.json", {"engines": metrics, "host": host_info(), "lang": lang,
                                      "note": "speed and memory are measured; similarity and naturalness are for "
                                              "listening"})
    # measurement proxies for each take (WER needs whisper.cpp)
    screen = {}
    for e in entries:
        segs = transcribe(out / e["file"], lang) if not a.no_asr else None
        take = {"id": e["label"], "file": str(out / e["file"]), "script": e["text"]}
        if segs is not None:
            take["transcript_text"] = " ".join(s["text"] for s in segs)
        try:
            r = voice_screen.screen_take(take)
            screen[e["label"]] = {k: r.get(k) for k in ("duration_s", "wer", "syllables_per_s", "flags", "transcript")}
        except Exception as ex:      # noqa: BLE001
            screen[e["label"]] = {"error": str(ex)}
    write_json(out / "screen.json", screen)
    write_audition_page(out, entries, sides, lang, a.id, identity_for(read_json(vd / "voice.json"), lang))
    print(f"audition package: {out / 'index.html'}  ({len(entries)} clips, blind labels; key in .key.json)")
    for eng, m in metrics.items():
        print(f"  {eng}: load {m['load_s']} s, mean RTF {m['mean_rtf']}, peak {m['peak_memory_gb']} GB")
    return 0


def write_audition_page(out, entries, sides, lang, vid, identity=()):
    by_side = {}
    for e in sorted(entries, key=lambda e: e["label"]):
        by_side.setdefault(e["side"], []).append(e)
    side_text = {s["id"]: s for s in sides}
    rows = []
    for sid, es in by_side.items():
        s = side_text.get(sid, {"title": "Recorded voice (controls: real recordings, hidden among the takes)",
                                "text": ""})
        rows.append(f"<section><h2>{html.escape(s.get('title', sid))}</h2>"
                    f"<p class=script>{html.escape(s.get('text', ''))}</p>")
        for e in es:
            rows.append(f"<div class=take><b>{e['label']}</b><audio controls preload=none src=\"{e['file']}\">"
                        f"</audio><input placeholder=\"notes: identity, naturalness, accent, emotion, pronunciation\" "
                        f"data-label=\"{e['label']}\"><select data-label=\"{e['label']}\"><option value=\"\">score"
                        "</option>" + "".join(f"<option>{n}</option>" for n in range(1, 6)) + "</select></div>")
        rows.append("</section>")
    page = f"""<!DOCTYPE html><html lang=en><meta charset=utf-8><title>Voice audition {html.escape(vid)} ({lang})</title>
<style>body{{font:15px/1.5 -apple-system,system-ui,sans-serif;max-width:900px;margin:2rem auto;padding:0 1rem;color:#1d1d1f}}
h1{{font-size:1.4rem}}section{{border-top:1px solid #ddd;padding:1rem 0}}.script{{color:#555;font-style:italic}}
.take{{display:flex;gap:.6rem;align-items:center;margin:.35rem 0}}.take b{{width:2.2rem}}audio{{height:32px}}
input{{flex:1;padding:.3rem}}button{{padding:.5rem 1rem;margin-top:1rem}}.note{{background:#f5f5f7;padding:.8rem;border-radius:8px}}</style>
<h1>Voice audition: {html.escape(vid)} ({lang})</h1>
<p class=note>Blind listening. Each letter is a take from one engine and profile, or a real recording hidden as a
control. All clips are level-matched to -20 LUFS. Listen with headphones, write what you hear, score 1 to 5, then
press <i>Save notes</i>. The key (<code>.key.json</code>) and measurements (<code>screen.json</code>,
<code>metrics.json</code>) are next to this page: open them only after your notes. A voice is approved only by
you, after listening.</p>
{''.join(f'<p class=note><b>Judge against how this person speaks:</b> {html.escape(t)}</p>' for t in identity)}
{''.join(rows)}
<button onclick="save()">Save notes</button>
<script>
function save(){{const o={{}};document.querySelectorAll('[data-label]').forEach(e=>{{o[e.dataset.label]=o[e.dataset.label]||{{}};
o[e.dataset.label][e.tagName=='SELECT'?'score':'note']=e.value}});
const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify({{at:new Date().toISOString(),notes:o}},null,2)],{{type:'application/json'}}));
a.download='listening-notes.json';a.click()}}
</script></html>"""
    (out / "index.html").write_text(page)


# ------------------------------------------------------------------ CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--library", required=True)
    p.add_argument("--engine-home", required=True)
    p.add_argument("--archive")
    p.add_argument("--sessions")
    p.add_argument("--scratch", help="temporary files (default: Scratch next to the sessions folder)")
    p.add_argument("--allow-internal", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--allow-any-fs", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--internal-floor-gib", type=float, help=argparse.SUPPRESS)
    p.add_argument("--internal-min-free-gib", type=float, help=argparse.SUPPRESS)
    p = sub.add_parser("doctor")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("setup")
    p.add_argument("--engines")
    p.add_argument("--yes", action="store_true")
    p = sub.add_parser("register")
    p.add_argument("--id", required=True)
    p.add_argument("--owner", required=True)
    p.add_argument("--consent", required=True, choices=("self", "written"))
    p.add_argument("--consent-statement")
    p.add_argument("--consent-file")
    p.add_argument("--consent-record")
    p.add_argument("--languages", required=True)
    p.add_argument("--scope")
    p.add_argument("--force", action="store_true")
    p = sub.add_parser("ingest")
    p.add_argument("--id", required=True)
    p.add_argument("files", nargs="+")
    p.add_argument("--lang", choices=LANGS, help="default: from the file name (en_documentary_01.wav)")
    p.add_argument("--register", choices=REGISTERS, help="default: from the file name, else natural")
    p.add_argument("--transcript")
    p.add_argument("--denoise", default="off", choices=("off", "light"))
    p.add_argument("--force", action="store_true", help="re-ingest a recording already in the library")
    p.add_argument("--accept-rejected", action="store_true",
                   help="store a recording that failed the checks, for drafts only: its profiles cannot be approved")
    eng_default = None
    p = sub.add_parser("clone")
    p.add_argument("--id", required=True)
    p.add_argument("--profile", required=True, choices=REGISTERS)
    p.add_argument("--lang", required=True, choices=LANGS)
    p.add_argument("--engine", default=eng_default)
    p.add_argument("--segment")
    p.add_argument("--replace", action="store_true")
    p = sub.add_parser("train")
    p.add_argument("--id", required=True)
    p.add_argument("--engine", default=eng_default)
    p = sub.add_parser("list")
    p.add_argument("--id")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("audition")
    p.add_argument("--id", required=True)
    p.add_argument("--profiles")
    p.add_argument("--engines")
    p.add_argument("--lang", choices=LANGS)
    p.add_argument("--takes", type=int, default=1)
    p.add_argument("--sides")
    p.add_argument("--out")
    p.add_argument("--seed", type=int, default=87)
    p.add_argument("--no-asr", action="store_true")
    p = sub.add_parser("prosody", help="measure sentence closure, pitch resets, stress, phrasing and joins")
    p.add_argument("--session", help="a narration session: every scene is measured against its script")
    p.add_argument("--audio", help="a recording (yours, or any take) to measure against --script")
    p.add_argument("--script", help="the script (Markdown or JSON); '*word*' marks the words meant to be stressed")
    p.add_argument("--scene", help="only this scene")
    p.add_argument("--joins", help="with --audio: seconds where separately generated pieces meet, comma-separated")
    p.add_argument("--lang", choices=("en", "es"))
    p.add_argument("--out", help="write the full report as JSON")
    p = sub.add_parser("review", help="build and serve a listening comparison with instant A/B and saved notes")
    p.add_argument("--spec", help="comparison spec JSON: passages, versions, your own recording, prosody reports")
    p.add_argument("--out", required=True, help="folder for the page (on the production drive)")
    p.add_argument("--serve", action="store_true", help="serve it on 127.0.0.1 after building")
    p.add_argument("--serve-only", action="store_true", help="serve an existing page without rebuilding")
    p.add_argument("--port", type=int, default=8871)
    p = sub.add_parser("narrate")
    p.add_argument("--id", required=True)
    p.add_argument("--profile", required=True, choices=REGISTERS)
    p.add_argument("--script", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--engine", default=eng_default)
    p.add_argument("--lang", choices=LANGS)
    p.add_argument("--takes", type=int, default=1)
    p.add_argument("--name")
    p.add_argument("--seed", type=int, default=87)
    p.add_argument("--max-words", type=int, default=38)
    p.add_argument("--emphasis", choices=EMPHASIS_STYLES, default="caps",
                   help="how '*word*' stress marks reach the engine (default: capitals)")
    p.add_argument("--lexicon", help="production pronunciation lexicon JSON")
    p.add_argument("--no-asr", action="store_true")
    p = sub.add_parser("regenerate")
    p.add_argument("--session", required=True)
    p.add_argument("--para", required=True)
    p.add_argument("--takes", type=int, default=1)
    p.add_argument("--profile", choices=REGISTERS)
    p.add_argument("--select")
    p.add_argument("--seed", type=int)
    p = sub.add_parser("export")
    p.add_argument("--session", required=True)
    p.add_argument("--to", required=True)
    p.add_argument("--name")
    p = sub.add_parser("lexicon")
    p.add_argument("--id", required=True)
    p.add_argument("--lang", required=True, choices=LANGS)
    p.add_argument("--set", action="append")
    p.add_argument("--remove", action="append")
    p = sub.add_parser("approve")
    p.add_argument("--id", required=True)
    p.add_argument("--profile", required=True, choices=REGISTERS)
    p.add_argument("--lang", required=True, choices=LANGS)
    p.add_argument("--engine", default=eng_default)
    p.add_argument("--by", required=True)
    p.add_argument("--scope", required=True)
    p.add_argument("--note")
    p = sub.add_parser("note")
    p.add_argument("--id", required=True)
    p.add_argument("--kind", required=True, choices=("identity", "review"))
    p.add_argument("--lang", choices=LANGS)
    p.add_argument("--engine")
    p.add_argument("--verdict", choices=VERDICTS)
    p.add_argument("--session")
    p.add_argument("--text", required=True)
    p = sub.add_parser("mic-check")
    p.add_argument("--mode", required=True, choices=("quiet", "speech"))
    p.add_argument("--device", default="default")
    p.add_argument("--seconds", type=int, default=15, choices=range(3, 121), metavar="3-120")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("archive")
    p.add_argument("--id", required=True)
    p.add_argument("--to")
    a = ap.parse_args(argv)
    if hasattr(a, "engine") and a.engine is None:
        a.engine = engines_catalogue()["default_engine"]
    handlers = {"init": cmd_init, "doctor": cmd_doctor, "setup": cmd_setup, "register": cmd_register,
                "ingest": cmd_ingest, "clone": cmd_clone, "train": cmd_train, "list": cmd_list,
                "audition": cmd_audition, "narrate": cmd_narrate, "prosody": cmd_prosody, "review": cmd_review, "regenerate": cmd_regenerate, "export": cmd_export,
                "approve": cmd_approve, "lexicon": cmd_lexicon, "archive": cmd_archive, "note": cmd_note,
                "mic-check": cmd_mic_check}
    try:
        if a.cmd not in ("init",) and config_path().exists():
            storage_preflight(a, load_config())
        rc = handlers[a.cmd](a)
        for w in GUARD.watch:
            if w.exists() and w.is_dir():
                drop_appledouble(w)
        return rc
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 3
    except (LabError, voice_identity.RegistryError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired as e:
        print(f"error: timed out: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
