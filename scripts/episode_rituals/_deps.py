"""Optional raster dependencies, loaded on demand with an actionable message when absent.

The core (`core.py`) and the cue/parameter checks run on the standard library alone. Rendering needs
skia-python and numpy, installed by the production in its own virtual environment (see
references/episode-ritual-templates.md); nothing is installed globally. The extras, their install command and
the refusal live in one place, `scripts/optional_extras.py`, shared with performance2d and `splice.py doctor`.
"""
import optional_extras


def require(name):
    return optional_extras.require(name, "episode_rituals rendering")
