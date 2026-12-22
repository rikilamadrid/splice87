"""One small launchd job per brand, every ten minutes. It runs only the installed skill, never a checkout."""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess as sp
import sys
from pathlib import Path

from .core import Stop, private_dir

INSTALLED = Path(".agents/skills/splice87/scripts/distribution_studio.py")


def label(brand):
    return "com.splice87.distribution." + brand.slug


def launchctl(*args):
    return sp.run(["launchctl", *args], capture_output=True, text=True, timeout=30).returncode


def loaded(name, ctl=launchctl):
    """Whether a job is loaded. If that cannot be read, say so: the caller must not guess."""
    if sys.platform != "darwin" and ctl is launchctl:
        raise Stop("Schedules need macOS")
    if ctl("print", f"gui/{os.getuid()}") != 0:
        raise Stop("Cannot read this Mac's schedules")
    return ctl("print", f"gui/{os.getuid()}/{name}") == 0


def path_of(brand, home=None):
    return (home or Path.home()) / "Library" / "LaunchAgents" / (label(brand) + ".plist")


def job(brand, script):
    tools = [str(Path(p).parent) for p in map(shutil.which, ("vercel", "node", "ffmpeg", "python3")) if p]
    logs = private_dir(brand.folder / "logs")
    return {"Label": label(brand), "ProgramArguments": ["/usr/bin/caffeinate", "-i", sys.executable, "-B", str(script), "run", brand.slug],
            "StartInterval": 600, "RunAtLoad": True, "ProcessType": "Background", "LowPriorityIO": True,
            "EnvironmentVariables": {"PATH": ":".join(dict.fromkeys([*tools, "/usr/bin", "/bin", "/usr/sbin", "/sbin"])), "LANG": "en_US.UTF-8"},
            "StandardOutPath": str(logs / "launchd.log"), "StandardErrorPath": str(logs / "launchd.log")}


def install(brand, *, home=None, ctl=launchctl):
    script = (home or Path.home()) / INSTALLED
    if not script.is_file():
        raise Stop("The installed SPLICE87 does not have distribution-studio yet. Release and install it first")
    clash(brand, ctl)
    path = path_of(brand, home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(job(brand, script)))
    ctl("bootout", f"gui/{os.getuid()}/{label(brand)}")
    if ctl("bootstrap", f"gui/{os.getuid()}", str(path)) != 0:
        raise Stop("macOS refused the schedule")
    return path


def remove(brand, *, home=None, ctl=launchctl):
    ctl("bootout", f"gui/{os.getuid()}/{label(brand)}")
    path_of(brand, home).unlink(missing_ok=True)


def known(name, ctl=launchctl, home=None):
    """A mistyped name would look like a job that is safely off. It counts only if it is loaded or its file exists."""
    return ((home or Path.home()) / "Library" / "LaunchAgents" / (name + ".plist")).is_file() or loaded(name, ctl)


def clash(brand, ctl=launchctl):
    """A migrated brand never runs while its old studio's schedule is loaded, or if that cannot be checked."""
    for name in (brand.config["legacy"] or {}).get("schedules", []):
        if loaded(name, ctl):
            raise Stop(f"The old schedule {name} is still loaded. Two schedulers must never serve the same accounts")
