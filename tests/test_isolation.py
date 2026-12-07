#!/usr/bin/env python3
"""Tests never reach the real home, real leases or real applications: isolation by default, native tests opt-in and
exclusive. Synthetic only; reads the real lease files and never writes them.

    python3 tests/test_isolation.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(HERE / "native"))
import splice_home as H  # noqa: E402
import native_guard as NG  # noqa: E402


def child(code, **env):
    e = {k: v for k, v in os.environ.items() if k not in ("FILM_EDITOR_HOME", "SPLICE87_HOME", "SPLICE87_TEST_ISOLATION",
                                                         "SPLICE87_ALLOW_REAL_HOME", "SPLICE87_NATIVE")}
    e.update(env)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, cwd=str(ROOT / "scripts"))


class HomeIsolation(unittest.TestCase):
    CODE = "import unittest, splice_home as H, os; print(H.data_home()); print(os.environ.get('SPLICE87_TEST_ISOLATION'))"

    def test_under_unittest_with_no_home_variable_a_throwaway_home_is_used(self):
        real = H.default_home()
        r = child(self.CODE)
        self.assertEqual(r.returncode, 0, r.stderr)
        home, marker = r.stdout.split()
        self.assertNotEqual(Path(home), real)
        self.assertIn("splice87-test-home-", home)
        self.assertEqual(marker, "1")

    def test_the_marker_makes_a_child_of_a_test_isolated_too(self):
        r = child("import splice_home as H; print(H.data_home())", SPLICE87_TEST_ISOLATION="1")
        self.assertIn("splice87-test-home-", r.stdout)

    def test_an_explicit_home_variable_still_wins_and_a_plain_run_still_uses_the_real_home(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(child(self.CODE, FILM_EDITOR_HOME=d).stdout.split()[0], d)
        plain = child("import splice_home as H; print(H.data_home())")
        self.assertEqual(Path(plain.stdout.strip()), H.default_home(), "outside tests nothing changes")

    def test_the_real_home_needs_a_deliberate_opt_out(self):
        r = child(self.CODE, SPLICE87_ALLOW_REAL_HOME="1", SPLICE87_NATIVE="1")
        self.assertEqual(Path(r.stdout.split()[0]), H.default_home())

    def test_an_inherited_allow_variable_alone_does_not_switch_isolation_off_under_unittest(self):
        r = child(self.CODE, SPLICE87_ALLOW_REAL_HOME="1")
        self.assertIn("splice87-test-home-", r.stdout)
        r = child("import splice_home as H; print(H.data_home())", SPLICE87_ALLOW_REAL_HOME="1",
                  SPLICE87_TEST_ISOLATION="1")
        self.assertIn("splice87-test-home-", r.stdout, "nor in a child of a test")

    def test_the_marker_is_exported_even_when_a_home_variable_decides_the_home(self):
        with tempfile.TemporaryDirectory() as d:
            r = child(self.CODE, FILM_EDITOR_HOME=d)
            self.assertEqual(r.stdout.split(), [d, "1"])
            r = child(self.CODE, SPLICE87_HOME=d)
            self.assertEqual(r.stdout.split(), [d, "1"])

    def test_a_grandchild_of_a_test_with_an_explicit_home_still_refuses_the_real_home(self):
        """The guard used to be off in a child process whenever FILM_EDITOR_HOME was set, because nothing exported
        the marker; the grandchild here has no unittest of its own and only inherits the environment."""
        grandchild = ("import splice_home as H, sys\n"
                      "try:\n    H.refuse_real_state(H.real_homes()[0] / 'premiere-lease.json')\n"
                      "except RuntimeError:\n    print('refused')\nelse:\n    print('allowed')\n")
        parent = ("import unittest, splice_home as H, subprocess, sys\nH.data_home()\n"
                  f"print(subprocess.run([sys.executable, '-c', {grandchild!r}], capture_output=True, text=True).stdout.strip())")
        with tempfile.TemporaryDirectory() as d:
            r = child(parent, FILM_EDITOR_HOME=d)
        self.assertEqual(r.stdout.split(), ["refused"], r.stderr)

    def test_the_session_modules_lease_paths_in_this_process_are_not_the_real_ones(self):
        import session
        real = H.default_home()
        self.assertNotEqual(session.PREMIERE_LEASE.parent, real)
        self.assertNotEqual(session.OUTSTANDING.parent, real)


class NativeGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-ng-"))
        (self.tmp / ".film-editor").mkdir()
        self.saved = {k: os.environ.get(k) for k in ("SPLICE87_NATIVE", "SPLICE87_APP_BOUNDARY")}

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k, v in self.saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)

    def ok_run(self, *a):
        return subprocess.CompletedProcess(a, 0, "ok", "")

    def call(self, **kw):
        kw.setdefault("run", self.ok_run)
        kw.setdefault("others", [])
        kw.setdefault("port", {"state": "none"})
        return NG.problems(self.tmp, **kw)

    def test_nothing_runs_without_the_explicit_opt_in_and_the_unit_test_boundary_is_not_native(self):
        os.environ.pop("SPLICE87_NATIVE", None)
        os.environ["SPLICE87_APP_BOUNDARY"] = "fake"
        got = " | ".join(self.call())
        self.assertIn("opt-in", got)
        self.assertIn("unit-test boundary", got)

    def test_a_project_that_is_not_marked_disposable_is_refused(self):
        os.environ["SPLICE87_NATIVE"] = "1"
        os.environ.pop("SPLICE87_APP_BOUNDARY", None)
        self.assertIn("DISPOSABLE", " | ".join(self.call()))
        (self.tmp / ".film-editor" / "DISPOSABLE").touch()
        self.assertEqual(self.call(), [])

    def test_exclusive_ownership_must_be_shown_not_assumed(self):
        os.environ["SPLICE87_NATIVE"] = "1"
        os.environ.pop("SPLICE87_APP_BOUNDARY", None)
        (self.tmp / ".film-editor" / "DISPOSABLE").touch()
        lost = lambda *a: subprocess.CompletedProcess(a, 2, "NOT HELD: the premiere lease is held", "")  # noqa: E731
        self.assertIn("does not hold both", " | ".join(self.call(run=lost)))
        self.assertIn("another session is open", " | ".join(self.call(others=[{"pid": 42}])))
        self.assertIn("cannot be inspected", " | ".join(self.call(others=None)))
        self.assertIn("connector port", " | ".join(self.call(port={"state": "other"})))

    def test_native_scripts_are_never_discovered_as_tests(self):
        names = [p.name for p in (HERE / "native").glob("*.py")]
        self.assertTrue(names)
        self.assertFalse([n for n in names if n.startswith("test_")], "a native test named test_* would run in CI")

    def test_the_native_lifecycle_test_calls_the_guard_before_launching_anything(self):
        src = (HERE / "native" / "native_app_lifecycle.py").read_text()
        self.assertLess(src.index("native_guard.require"), src.index('run(S / "app_lifecycle.py", "discover")'))


if __name__ == "__main__":
    unittest.main()
