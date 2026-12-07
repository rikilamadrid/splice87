"""Where SPLICE 87 keeps the director's personal data (profiles, preferences, keys, journals, contributions).

Resolution, in order:
  1. FILM_EDITOR_HOME  (the original variable; a stable contract, and what every test sets)
  2. SPLICE87_HOME     (alias under the new name)
  3. ~/.splice87       when it exists, or when ~/.film-editor does not (new installations)
  4. ~/.film-editor    an installation that has not run `install.sh migrate-home` yet keeps working unchanged
After `install.sh migrate-home`, ~/.film-editor is a symlink to ~/.splice87, so absolute paths recorded in older
manifests, journals and project adapters stay valid. Production folders keep their `.film-editor/` metadata folder.

Under unittest (or a child of it) with neither variable set, a throwaway home replaces 3 and 4: tests never touch the real
home. SPLICE87_ALLOW_REAL_HOME=1 opts out, for a deliberate native run.
"""
import os
import pwd
import sys
import tempfile
from pathlib import Path

NEW, OLD = ".splice87", ".film-editor"
_TEST_HOME = None


def default_home(home=None):
    home = Path(home) if home else Path.home()
    new, old = home / NEW, home / OLD
    return new if new.exists() or not old.exists() else old


def under_test():
    """True while the unittest framework is loaded in this process, or in a child of one that exported the marker.
    Tests are isolated by default: they never reach the real home (leases, indexes, keys, journals)."""
    return os.environ.get("SPLICE87_ALLOW_REAL_HOME") != "1" and (
        "unittest" in sys.modules or os.environ.get("SPLICE87_TEST_ISOLATION") == "1")


def data_home():
    for var in ("FILM_EDITOR_HOME", "SPLICE87_HOME"):
        if os.environ.get(var):
            return Path(os.environ[var]).expanduser()
    if under_test():
        global _TEST_HOME
        if _TEST_HOME is None:
            _TEST_HOME = tempfile.mkdtemp(prefix="splice87-test-home-")
        # children (scripts run by tests) inherit the same synthetic home and the same marker
        os.environ.setdefault("FILM_EDITOR_HOME", _TEST_HOME)
        os.environ["SPLICE87_TEST_ISOLATION"] = "1"
        return Path(_TEST_HOME)
    return default_home()


def real_homes():
    """The account's real data homes, from the password database and not from $HOME (a test may point $HOME at
    a temp folder; it must not be able to hide the real one)."""
    base = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return [base / NEW, base / OLD]


def refuse_real_state(path):
    """Tests never take a real lease or write the real index (#70). Under unittest (or a child of it), a path inside
    the real data home raises instead of being written; a deliberate native run opts out with
    SPLICE87_ALLOW_REAL_HOME=1 (under_test() is then false) and so does anything outside a test."""
    if not under_test():
        return
    shown = Path(os.path.abspath(os.path.expanduser(str(path))))
    resolved = Path(os.path.realpath(shown))
    for home in real_homes():
        for target in {home, Path(os.path.realpath(home))}:
            if any(candidate == target or target in candidate.parents for candidate in (shown, resolved)):
                raise RuntimeError(f"a test tried to write {path}, inside the real data home {home}: "
                                   "use FILM_EDITOR_HOME (a temp folder) or the isolated default")
