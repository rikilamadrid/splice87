"""Optional Python extras: what they enable, whether this interpreter has them, and how to install them.

The core of SPLICE87 runs on the Python standard library. Raster rendering in `scripts/performance2d` and
`scripts/episode_rituals` needs two optional packages, skia-python and NumPy. They are never installed by
SPLICE87 and never imported at module load: each feature asks for them when it draws pixels and refuses with
the install command when they are absent. Licences are recorded in LICENSES/registry.json.

    python3 optional_extras.py [--json]     report the extras for this Python interpreter
"""
import importlib
import importlib.metadata
import importlib.util
import json
import sys

INSTALL = "python3 -m pip install skia-python numpy"
WHERE = "in the production's virtual environment, never globally"
USED_BY = "raster rendering in performance2d and episode_rituals (PNG stills, video encodes)"

# distribution name on PyPI -> module it provides
EXTRAS = {"skia-python": "skia", "numpy": "numpy"}


class MissingExtra(RuntimeError):
    """An optional extra a feature needs is not installed in this Python."""


def refusal(feature, missing):
    return (f"{feature} needs the optional {' and '.join(missing)}, not installed in this Python "
            f"({sys.executable}). Install them {WHERE}: {INSTALL}")


def require(module, feature):
    """Import an optional module on demand, or raise MissingExtra with the install command."""
    try:
        return importlib.import_module(module)
    except ImportError as e:
        dist = next((d for d, m in EXTRAS.items() if m == module), module)
        if importlib.util.find_spec(module) is not None:     # present, but a native library it needs is not
            raise MissingExtra(f"{feature} needs {dist}, which is installed in this Python ({sys.executable}) but "
                               f"cannot load: {e}. Install the system library it names (on Linux, libegl1 and "
                               f"libgl1 for skia-python)") from e
        raise MissingExtra(refusal(feature, [dist])) from e


def status():
    """{dist: {"module", "installed", "version"}} without importing the packages."""
    out = {}
    for dist, module in EXTRAS.items():
        installed = importlib.util.find_spec(module) is not None
        try:
            version = importlib.metadata.version(dist) if installed else None
        except importlib.metadata.PackageNotFoundError:
            version = None
        out[dist] = {"module": module, "installed": installed, "version": version}
    return out


def report():
    st = status()
    return {"optional": True, "python": sys.executable, "used_by": USED_BY, "packages": st,
            "ready": all(r["installed"] for r in st.values()), "install": INSTALL, "where": WHERE}


def summary(rep=None):
    rep = rep or report()
    pkgs = ", ".join(f"{d} {(r['version'] or 'installed') if r['installed'] else 'not installed'}"
                     for d, r in rep["packages"].items())
    line = f"optional Python extras for {rep['used_by']}: {pkgs}"
    return line if rep["ready"] else f"{line}; to enable them, run `{rep['install']}` {rep['where']}"


def main(argv=None):
    rep = report()
    print(json.dumps(rep, indent=1) if "--json" in (argv if argv is not None else sys.argv[1:]) else summary(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
