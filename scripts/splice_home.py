"""Where SPLICE 87 keeps the director's personal data (profiles, preferences, keys, journals, contributions).

Resolution, in order:
  1. FILM_EDITOR_HOME  (the original variable; a stable contract, and what every test sets)
  2. SPLICE87_HOME     (alias under the new name)
  3. ~/.splice87       when it exists, or when ~/.film-editor does not (new installations)
  4. ~/.film-editor    an installation that has not run `install.sh migrate-home` yet keeps working unchanged
After `install.sh migrate-home`, ~/.film-editor is a symlink to ~/.splice87, so absolute paths recorded in older
manifests, journals and project adapters stay valid. Production folders keep their `.film-editor/` metadata folder.

Under unittest (or a child of it) with neither variable set, a throwaway home replaces 3 and 4: tests never touch the real
home. SPLICE87_ALLOW_REAL_HOME=1 opts out only together with SPLICE87_NATIVE=1 (the native-test marker, tests/native):
an ALLOW variable inherited from a shell cannot switch the isolation off for a unit test.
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
    Tests are isolated by default: they never reach the real home (leases, indexes, keys, journals). Being under test
    exports SPLICE87_TEST_ISOLATION=1 (whether or not a home variable is set), so every child of a test is isolated
    too. SPLICE87_ALLOW_REAL_HOME=1 lifts it only for a deliberate native run, which also sets SPLICE87_NATIVE=1."""
    if "unittest" not in sys.modules and os.environ.get("SPLICE87_TEST_ISOLATION") != "1":
        return False
    if os.environ.get("SPLICE87_ALLOW_REAL_HOME") == "1" and os.environ.get("SPLICE87_NATIVE") == "1":
        return False
    os.environ["SPLICE87_TEST_ISOLATION"] = "1"
    return True


def data_home():
    under_test()                      # exports the marker even when a home variable decides the answer
    for var in ("FILM_EDITOR_HOME", "SPLICE87_HOME"):
        if os.environ.get(var):
            return Path(os.environ[var]).expanduser()
    if under_test():
        global _TEST_HOME
        if _TEST_HOME is None:
            _TEST_HOME = tempfile.mkdtemp(prefix="splice87-test-home-")
        # children (scripts run by tests) inherit the same synthetic home and the same marker
        os.environ.setdefault("FILM_EDITOR_HOME", _TEST_HOME)
        return Path(_TEST_HOME)
    return default_home()


def real_homes():
    """The account's real data homes, from the password database and not from $HOME (a test may point $HOME at
    a temp folder; it must not be able to hide the real one). An account the database cannot name falls back to
    the home the shell would expand."""
    try:
        base = Path(pwd.getpwuid(os.getuid()).pw_dir)
    except (KeyError, OSError):
        base = Path(os.path.expanduser("~"))
    return [base / NEW, base / OLD]


def _folded(path):
    """A path compared the way the volume compares names: macOS volumes are case-insensitive by default."""
    text = str(path)
    return text.casefold() if sys.platform == "darwin" else text


def _inside(candidate, home):
    """Whether `candidate` is `home` or below it: by name (case-folded on macOS), and by identity, so a different
    spelling of the same folder (~/.Splice87 on a case-insensitive volume, a link, a bind) cannot slip through."""
    here, there = _folded(candidate), _folded(home)
    if here == there or here.startswith(there.rstrip(os.sep) + os.sep):
        return True
    try:
        target = os.stat(home)
    except OSError:
        return False
    for ancestor in (candidate, *candidate.parents):
        try:
            seen = os.stat(ancestor)
        except OSError:
            continue                                       # not there yet: the nearest existing ancestor decides
        if (seen.st_dev, seen.st_ino) == (target.st_dev, target.st_ino):
            return True
    return False


def refuse_real_state(path):
    """Tests never take a real lease or write the real index (#70). Under unittest (or a child of it), a path inside
    the real data home raises instead of being written; a deliberate native run opts out (see under_test) and so
    does anything outside a test."""
    if not under_test():
        return
    shown = Path(os.path.abspath(os.path.expanduser(str(path))))
    resolved = Path(os.path.realpath(shown))
    for home in real_homes():
        for target in {home, Path(os.path.realpath(home))}:
            if any(_inside(candidate, target) for candidate in (shown, resolved)):
                raise RuntimeError(f"a test tried to write {path}, inside the real data home {home}: "
                                   "use FILM_EDITOR_HOME (a temp folder) or the isolated default")
