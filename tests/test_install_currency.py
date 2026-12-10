#!/usr/bin/env python3
"""Tests for scripts/install_currency.py: version, commit, latest release (cached, offline), capability inventory.

    python3 tests/test_install_currency.py

Synthetic skill checkouts in a temporary folder (a throwaway git repository with release tags). No network: the
module boundary sets SPLICE87_OFFLINE=1, and the latest release is stated with SPLICE87_LATEST_RELEASE or a cache.
"""
import datetime as dt
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_testkit import ModuleEnv  # noqa: E402

SKILL = Path(__file__).resolve().parents[1]
ENV = ModuleEnv.temp_home(prefix="fe-currency-home-", SPLICE87_OFFLINE="1", SPLICE87_LATEST_RELEASE=None)
ENV.install(globals())


def load():
    spec = importlib.util.spec_from_file_location("install_currency_t", SKILL / "scripts" / "install_currency.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                   check=True, capture_output=True, text=True)


def write_skill(root, version, scripts, registry=(), cards=1):
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "assets" / "studio" / "registry").mkdir(parents=True, exist_ok=True)
    (root / "references" / "techniques").mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(f'---\nname: splice87\nmetadata:\n  version: "{version}"\n'
                                   '  repository: "https://github.com/example/splice87"\n---\n# x\n')
    for s in scripts:
        (root / "scripts" / s).write_text("# s\n")
    for r in registry:
        (root / "assets" / "studio" / "registry" / f"{r}.json").write_text(json.dumps({"id": r}))
    (root / "references" / "techniques" / "story.md").write_text(
        "".join(f"## ST{i} · card {i}\n\nbody\n" for i in range(1, cards + 1)))


class Currency(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fe-currency-"))
        self.repo = self.tmp / "splice87"
        self.repo.mkdir()
        self.IC = load()
        os.environ.pop("SPLICE87_LATEST_RELEASE", None)
        (Path(os.environ["FILM_EDITOR_HOME"]) / "release-check.json").unlink(missing_ok=True)

    def tearDown(self):
        os.environ.pop("SPLICE87_LATEST_RELEASE", None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def checkout(self):
        git(self.repo, "init", "-q", "-b", "main")
        write_skill(self.repo, "1.0.0", ["a.py", "b.py"], ["cap-one"], cards=2)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "1.0.0")
        git(self.repo, "tag", "v1.0.0")
        write_skill(self.repo, "1.1.0", ["a.py", "b.py", "c.py"], ["cap-one", "cap-two"], cards=3)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "1.1.0")

    def test_ahead_of_release_is_a_note_and_capability_changes_are_listed(self):
        self.checkout()
        os.environ["SPLICE87_LATEST_RELEASE"] = "v1.0.0"
        r = self.IC.check(self.repo)
        self.assertEqual(r["verdict"], "ahead")
        self.assertEqual(r["install"], "checkout")
        self.assertTrue(r["commit"])
        self.assertEqual(r["vs_release"]["scripts_added"], ["c.py"])
        self.assertEqual(r["vs_release"]["registry_added"], ["cap-two"])
        self.assertEqual(r["vs_release"]["technique_cards_delta"], 1)
        text = "\n".join(self.IC.summary_lines(r))
        self.assertIn("installed 1.1.0 @ ", text)
        self.assertIn("latest release v1.0.0", text)
        self.assertIn("1 scripts not in the release: c.py", text)
        self.assertNotIn("WARNING", text)
        self.assertEqual(self.IC.main(["--skill-dir", str(self.repo)]), 0)

    def test_outdated_install_warns_and_prints_the_update_command_without_running_it(self):
        self.checkout()
        head = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
        os.environ["SPLICE87_LATEST_RELEASE"] = "v1.2.0"
        r = self.IC.check(self.repo)
        self.assertEqual(r["verdict"], "outdated")
        text = "\n".join(self.IC.summary_lines(r))
        self.assertIn("WARNING: outdated install", text)
        self.assertIn(f'git -C "{self.repo.resolve()}" pull --ff-only', text)
        self.assertEqual(self.IC.main(["--skill-dir", str(self.repo)]), 2)
        after = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
        self.assertEqual(head, after)

    def test_a_dirty_or_untagged_checkout_is_unvalidated_without_changing_the_verdict(self):
        self.checkout()                                            # HEAD is 1.1.0, untagged
        os.environ["SPLICE87_LATEST_RELEASE"] = "v1.1.0"
        r = self.IC.check(self.repo)
        self.assertEqual(r["verdict"], "current")
        self.assertEqual(r["validation"]["state"], "unvalidated")
        self.assertIn("is not a release tag", r["validation"]["reasons"][0])
        text = "\n".join(self.IC.summary_lines(r))
        self.assertIn("UNVALIDATED: this runtime is not a clean release checkout", text)
        self.assertNotIn("WARNING", text)
        self.assertEqual(self.IC.main(["--skill-dir", str(self.repo)]), 0)   # a clear warning, never a refusal
        git(self.repo, "tag", "v1.1.0")
        r = self.IC.check(self.repo)
        self.assertEqual((r["validation"]["state"], r["release_tag"]), ("validated", "v1.1.0"))
        self.assertNotIn("UNVALIDATED", "\n".join(self.IC.summary_lines(r)))
        (self.repo / "scripts" / "a.py").write_text("# edited\n")
        r = self.IC.check(self.repo)
        self.assertEqual(r["validation"]["state"], "unvalidated")
        self.assertEqual(r["validation"]["reasons"], ["the working tree has uncommitted changes"])
        self.assertEqual(self.IC.main(["--skill-dir", str(self.repo)]), 0)

    def test_an_outdated_unvalidated_checkout_still_exits_outdated(self):
        self.checkout()
        os.environ["SPLICE87_LATEST_RELEASE"] = "v1.2.0"
        r = self.IC.check(self.repo)
        self.assertEqual((r["verdict"], r["validation"]["state"]), ("outdated", "unvalidated"))
        self.assertEqual(self.IC.main(["--skill-dir", str(self.repo)]), 2)

    def test_same_version_is_current(self):
        self.checkout()
        os.environ["SPLICE87_LATEST_RELEASE"] = "v1.1.0"
        self.assertEqual(self.IC.check(self.repo)["verdict"], "current")

    def test_offline_without_cache_is_unknown_never_a_failure(self):
        write_skill(self.repo, "1.1.0", ["a.py"])
        r = self.IC.check(self.repo)
        self.assertEqual(r["verdict"], "unknown")
        self.assertIsNone(r["release"]["latest"])
        self.assertIn("latest release unknown", self.IC.summary_lines(r)[0])
        self.assertEqual(self.IC.main(["--skill-dir", str(self.repo)]), 0)

    def test_cache_is_used_with_its_age_and_a_copy_install_gets_install_sh(self):
        write_skill(self.repo, "1.0.0", ["a.py"])
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=30)).isoformat()
        (Path(os.environ["FILM_EDITOR_HOME"]) / "release-check.json").write_text(
            json.dumps({"latest": "v1.3.0", "source": "github-release", "checked_at": old}))
        r = self.IC.check(self.repo)
        self.assertEqual(r["install"], "copy")
        self.assertEqual(r["verdict"], "outdated")
        self.assertTrue(r["release"]["cached"])
        self.assertIn("install.sh", r["update_command"])
        self.assertIn("checked 30 h ago", self.IC.summary_lines(r)[0])

    def test_inventory_hash_changes_with_capabilities(self):
        write_skill(self.repo, "1.0.0", ["a.py"])
        h1 = self.IC.local_inventory(self.repo)["hash"]
        (self.repo / "scripts" / "new_tool.py").write_text("#\n")
        self.assertNotEqual(h1, self.IC.local_inventory(self.repo)["hash"])

    def test_the_real_skill_reports_its_version(self):
        r = self.IC.check(SKILL)
        self.assertRegex(r["version"], r"^\d+\.\d+\.\d+$")
        self.assertIn("install_currency.py", r["inventory"]["scripts"])


if __name__ == "__main__":
    unittest.main()
