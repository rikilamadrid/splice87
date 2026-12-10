"""Optional raster dependencies, loaded on demand with an actionable message when absent.

The core (`core.py`) and the cue/parameter checks run on the standard library alone. Rendering needs
skia-python and numpy, installed by the production in its own virtual environment (see
references/episode-ritual-templates.md); nothing is installed globally.
"""
import importlib


def require(name):
    try:
        return importlib.import_module(name)
    except ImportError as e:  # pragma: no cover - depends on the machine
        raise RuntimeError(f"episode_rituals rendering needs the optional package '{name}': install skia-python and "
                           f"numpy in the production's virtual environment") from e
