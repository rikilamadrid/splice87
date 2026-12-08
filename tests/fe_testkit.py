"""Shared test plumbing: per-module environment and unittest adapters for the script-style suites.

Not a test module (the name does not match test*.py). Each test file must pass both alone
(`python3 tests/test_x.py`, as CI runs it) and inside one process with every other file
(`python3 -m unittest discover -s tests`). Two things break the second case:

* environment set at import time. Discovery imports every module before any test runs, so the
  last module to set FILM_EDITOR_HOME or FILM_EDITOR_STORAGE_POLICY wins for all of them. A module
  declares its environment with ModuleEnv instead; it is applied in setUpModule (or at the start of
  the script's main()) and restored in tearDownModule.
* script-style suites (a CASES list and a main()) have no TestCase, so discovery ran none of their
  cases. cases_testcase() and main_testcase() expose them to unittest without changing how the
  script itself runs.
"""
import json
import os
import shlex
import shutil
import sys
import tempfile
import unittest
os.environ.setdefault("SPLICE87_APP_BOUNDARY", "fake")   # unit tests never launch or drive real apps
# builds in tests read a healthy synthetic host, never this machine's memory or its Adobe processes
os.environ.setdefault("FILM_EDITOR_MEMORY_SAMPLES", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                                 "fixtures", "memory-healthy.jsonl"))

UNSET = object()


def fake_audio_meter(folder, stderr, status=0):
    """Intercept EBU R128 invocations and run real FFmpeg for all other subprocesses."""
    ffmpeg = shutil.which("ffmpeg")
    wrapper = folder / "ffmpeg"
    wrapper.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f"  *ebur128=peak=true*) printf '%s\\n' {shlex.quote(stderr)} >&2; exit {status} ;;\n"
        f'  *) exec {shlex.quote(ffmpeg)} "$@" ;;\n'
        "esac\n"
    )
    wrapper.chmod(0o755)
    return os.pathsep.join((str(folder), os.environ["PATH"]))


def authorise_ambient(home):
    """Register the environment this test runs in (a developer's own Claude Code or Codex session, or none under CI)
    in the test's data home, so a build that holds a project lease passes the claim gates (`session.claim_gates`)
    in this process and in the children it starts, whatever harness happens to be running the tests. Without a
    harness process nothing can own a lease and nothing is registered. -> the register path, or None."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
    import session
    env = session.environment()
    if not env.get("pid"):
        return None
    register = os.path.join(str(home), "environments.json")
    import splice_home
    splice_home.refuse_real_state(register)      # a test never rewrites the real authorisation register
    with open(register, "w") as f:
        json.dump({"environments": [{"harness": env["harness"], "config_dir": str(env["config_dir"]),
                                     "account": env["account"], "label": "unit tests", "basis": "scratch test"}]}, f)
    return register


def authorise_for(testcase, home):
    """authorise_ambient() for one test: this process reads the register of `home` until the test is over."""
    import session
    from unittest import mock
    register = authorise_ambient(home)
    if register:
        patcher = mock.patch.object(session, "REGISTER", type(session.REGISTER)(register))
        patcher.start()
        testcase.addCleanup(patcher.stop)


class ModuleEnv:
    """Environment variables a test module needs while its tests run. None removes a variable."""

    def __init__(self, **values):
        self.values = values
        self._saved = None

    @classmethod
    def temp_home(cls, prefix="film-editor-test-home-", **values):
        """A fresh FILM_EDITOR_HOME (never the real journal) plus any other variables."""
        return cls(FILM_EDITOR_HOME=tempfile.mkdtemp(prefix=prefix), **values)

    def __getitem__(self, key):
        return self.values[key]

    def apply(self):
        if self._saved is not None:
            return
        self._saved = {k: os.environ.get(k, UNSET) for k in self.values}
        for k, v in self.values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = str(v)
        self._register = None
        if self.values.get("FILM_EDITOR_HOME") and "session" in sys.modules:
            register = authorise_ambient(self.values["FILM_EDITOR_HOME"])
            if register:                      # this process reads the register from the module-level constant
                self._register = (sys.modules["session"], sys.modules["session"].REGISTER)
                sys.modules["session"].REGISTER = type(self._register[1])(register)

    def restore(self):
        if self._saved is None:
            return
        if getattr(self, "_register", None):
            self._register[0].REGISTER = self._register[1]
            self._register = None
        for k, v in self._saved.items():
            if v is UNSET:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._saved = None

    def install(self, namespace):
        """Define setUpModule/tearDownModule in a test module's namespace (pass globals())."""
        namespace["setUpModule"] = self.apply
        namespace["tearDownModule"] = self.restore


def cases_testcase(module_name, cases, skip_exc, name="ScriptCases"):
    """A TestCase with one test per @case function, so discovery runs a script-style suite.
    skip_exc (the suite's own Skip) becomes a unittest skip. The class carries module_name as its
    module, so that module's setUpModule/tearDownModule wrap it."""
    def make(fn):
        def test(self):
            try:
                fn()
            except skip_exc as why:
                self.skipTest(str(why))
        test.__doc__ = fn.__doc__
        return test

    # numbered so unittest's alphabetical method order is the suite's own definition order, as main() runs it
    body = {}
    for i, fn in enumerate(cases):
        t = make(fn)
        t.__name__ = f"test_{i:03d}_{fn.__name__}"
        body[t.__name__] = t
    body["__module__"] = module_name
    return type(name, (unittest.TestCase,), body)


_PERMISSIVE = []


def permissive_storage_policy():
    """Path of a storage policy whose tiers never refuse, so a test's result does not depend on this machine's free
    disk space (the tiers themselves are tested in test_storage.py with their own policies)."""
    if not _PERMISSIVE:
        fd, path = tempfile.mkstemp(prefix="fe-permissive-policy-", suffix=".json")
        with os.fdopen(fd, "w") as f:
            json.dump({"tiers_gb": {"healthy": 0, "warning": 0, "restricted": 0, "critical": 0}}, f)
        _PERMISSIVE.append(path)
    return _PERMISSIVE[0]


def main_testcase(module_name, main, name="ScriptMain"):
    """A TestCase that runs a monolithic script main() and expects exit status 0."""
    def test_main(self):
        saved = os.environ.get("FILM_EDITOR_STORAGE_POLICY")
        os.environ["FILM_EDITOR_STORAGE_POLICY"] = permissive_storage_policy()
        try:
            rc = main()
        finally:
            if saved is None:
                os.environ.pop("FILM_EDITOR_STORAGE_POLICY", None)
            else:
                os.environ["FILM_EDITOR_STORAGE_POLICY"] = saved
        self.assertTrue(rc == 0 and rc is not False, f"main() returned {rc!r}")

    return type(name, (unittest.TestCase,), {"__module__": module_name, "test_main": test_main})


def make_delivery_package(root, platforms=("youtube", "instagram")):
    """A complete, valid delivery package in <root>/exports (tiny synthetic media made with ffmpeg)."""
    import json
    import subprocess
    from pathlib import Path
    root = Path(root)

    def ff(*args):
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str, args)], check=True)

    ex, th, pub = root / "exports", root / "exports" / "thumbnails", root / "exports" / "publication"
    for d in (ex / "qa", th / "source", pub, root / "editing"):
        d.mkdir(parents=True, exist_ok=True)
    name = root.name
    ff("-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30:duration=1", "-f", "lavfi", "-i", "sine=duration=1",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", ex / f"{name} master.mp4")
    pkg = {"schema": 1, "kind": "film-editor/delivery-package", "production": name, "platforms": list(platforms),
           "master": f"exports/{name} master.mp4", "exports": [],
           "metadata": {"title": "exports/publication/title.txt", "description": "exports/publication/description.md",
                        "credits": "exports/publication/credits.md"},
           "premiere_project": next((p.name for p in root.glob("*.prproj")), "Film.prproj"),
           "creative_review": {"file": "editing/review-notes.md", "reviewer": "independent reviewer", "author": "editor"}}
    if not (root / pkg["premiere_project"]).exists():
        (root / pkg["premiere_project"]).write_bytes(b"synthetic project")
    for plat, size, key, opts in (("youtube", "1280x720", "youtube_thumbnail", ["A", "B", "C"]),
                                  ("instagram", "1080x1920", "reel_cover", ["Cover A", "Cover B"])):
        if plat not in platforms:
            continue
        f = ex / f"{name} {plat}.mp4"
        ff("-i", ex / f"{name} master.mp4", "-c", "copy", f)
        (ex / "qa" / f"{plat}.qa.json").write_text(json.dumps({"results": [{"level": "PASS", "check": "loudness"}]}))
        pkg["exports"].append({"platform": plat, "file": f"exports/{f.name}", "qa": f"exports/qa/{plat}.qa.json"})
        w, h = map(int, size.split("x"))
        text = [[round(w * 0.1), round(h * 0.3), round(w * 0.5), round(h * 0.15)]] if plat == "youtube" else [[100, 300, 700, 200]]
        for o, colour in zip(opts, ("navy", "olive", "maroon")):          # distinct options
            ff("-f", "lavfi", "-i", f"color=c={colour}:size={size}:duration=1", "-frames:v", "1", "-q:v", "3", th / f"{o}.jpg")
            (th / f"{o}.jpg.json").write_text(json.dumps({"text_boxes": text, "subject_boxes": []}))
        (th / "source" / f"{opts[0]}.json").write_text("{}")
        pkg[key] = {"file": f"exports/thumbnails/{opts[0]}.jpg", "options": [f"exports/thumbnails/{o}.jpg" for o in opts],
                    "sources": "exports/thumbnails/source"}
    (pub / "title.txt").write_text(f"{name}\n")
    (pub / "description.md").write_text("A synthetic film.\n")
    (pub / "credits.md").write_text("## Music\nSynthetic tone, made for the test.\n\n## Rights\nNo third-party music.\n")
    (root / "editing" / "review-notes.md").write_text("Recommended: A. Verdict: ready.\n")
    import story_review                                  # a definitive package carries a review bound to its master
    rec = story_review.review_init(ex / f"{name} master.mp4", "independent reviewer", "editor")
    for category in story_review.CATEGORIES:
        rec["observations"][category].update(status="pass", at=["00:00:00.5"])
    (root / "editing" / "review-record.json").write_text(json.dumps(rec))
    pkg["creative_review"]["record"] = "editing/review-record.json"
    pkg["factual_integrity"] = {"not_applicable": {"reason": "synthetic film with no factual claims",
                                                   "approved_by": "director", "at": "2026-12-05"}}
    (ex / "delivery.json").write_text(json.dumps(pkg, indent=1))
    return ex / "delivery.json"
