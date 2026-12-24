#!/usr/bin/env python3
"""tools/worktrees.py: allocate only under the managed root, retire only what is preserved, prune only what is gone.

Every repository here is a throwaway one under a temporary folder; the real checkout is never touched."""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import worktrees as wt  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
SYSTEM_TEMP_ROOTS = wt.temp_roots
OLD = time.time() - 48 * 3600


def sh(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


class Worktrees(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix="s87-wt-test-")))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake_tmp = self.tmp / "faketmp"
        self.fake_tmp.mkdir()
        self.managed = self.tmp / "managed"
        self.volumes = self.tmp / "Volumes"
        env = dict(GIT_ENV, SPLICE87_WORKTREE_ROOT=str(self.managed), SPLICE87_MOUNT_ROOTS=str(self.volumes))
        for p in (mock.patch.dict(os.environ, env),
                  mock.patch.object(wt, "temp_roots", lambda: [str(self.fake_tmp)]),
                  mock.patch.object(wt, "process_cwds", lambda: [])):
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("SPLICE87_WORKTREE_BUDGET", None)
        self.origin = self.tmp / "origin.git"
        self.main = self.tmp / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.main)], check=True)
        (self.main / "README").write_text("hi\n")
        (self.main / ".gitignore").write_text("*.log\n__pycache__/\n")
        sh(self.main, "add", "-A")
        sh(self.main, "commit", "-qm", "init")
        sh(self.main, "remote", "add", "origin", str(self.origin))
        sh(self.main, "push", "-q", "-u", "origin", "main")

    # helpers ---------------------------------------------------------------------------------------------------
    def run_tool(self, *argv, repo=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = wt.main([*argv, "--repo", str(repo or self.main)])
        return code, out.getvalue(), err.getvalue()

    def allocate(self, name):
        code, out, err = self.run_tool("allocate", name)
        self.assertEqual(code, 0, err)
        return self.managed / name

    def commit(self, path, name="f.txt", text="x\n"):
        (path / name).write_text(text)
        sh(path, "add", name)
        sh(path, "commit", "-qm", f"add {name}")

    def age(self, path):
        for root, _, files in os.walk(path):
            for f in files:
                os.utime(os.path.join(root, f), (OLD, OLD))
        private = Path(sh(path, "rev-parse", "--absolute-git-dir"))
        if (private / "logs" / "HEAD").exists():
            os.utime(private / "logs" / "HEAD", (OLD, OLD))

    def state(self, path):
        code, out, _ = self.run_tool("list", "--json")
        for i in json.loads(out)["worktrees"]:
            if i["path"] == os.path.realpath(path):
                return i
        self.fail(f"{path} not listed")

    def retire(self, *argv):
        receipt = self.tmp / "receipt.json"
        code, out, err = self.run_tool("retire", *argv, "--receipt", str(receipt))
        return code, out + err, json.loads(receipt.read_text())

    # allocate --------------------------------------------------------------------------------------------------
    def test_allocate_under_managed_root_with_owner_record(self):
        path = self.allocate("feat-a")
        self.assertTrue(path.is_dir())
        self.assertEqual(sh(path, "branch", "--show-current"), "feat-a")
        private = Path(sh(path, "rev-parse", "--absolute-git-dir"))
        owner = json.loads((private / wt.OWNER_FILE).read_text())
        self.assertIn("created", owner)
        self.assertIn("user", owner)
        self.assertEqual(sh(path, "status", "--porcelain"), "")       # the owner record is not in the checkout
        info = self.state(path)
        self.assertEqual(info["location"], "managed")
        self.assertEqual(info["owner"]["branch"], "feat-a")

    def test_allocate_refuses_temp_dirs_existing_branch_and_bad_names(self):
        with mock.patch.dict(os.environ, {"SPLICE87_WORKTREE_ROOT": str(self.fake_tmp / "wts")}):
            code, _, err = self.run_tool("allocate", "x")
        self.assertEqual(code, 1)
        self.assertIn("temporary directory", err)
        self.assertFalse((self.fake_tmp / "wts").exists())
        self.allocate("y")
        code, _, err = self.run_tool("allocate", "z", "--branch", "y")
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertEqual(self.run_tool("allocate", "../escape")[0], 1)

    def test_default_temp_roots_include_system_temp(self):
        roots = SYSTEM_TEMP_ROOTS()
        self.assertIn(os.path.realpath("/tmp"), roots)
        self.assertIn(os.path.realpath(tempfile.gettempdir()), roots)

    # retire: dry run, apply, no --force, branches kept -------------------------------------------------------------
    def test_dry_run_by_default_then_apply_without_force_and_branch_kept(self):
        path = self.allocate("done")
        self.age(path)
        self.assertEqual(self.state(path)["state"], "RETIREABLE")
        code, out, receipt = self.retire(str(path))
        self.assertEqual(code, 0, out)
        self.assertTrue(path.is_dir())
        self.assertFalse(receipt["applied"])
        self.assertEqual(len(receipt["retired"]), 1)
        calls = []
        real_git = wt.git

        def spy(repo, *args):
            calls.append(args)
            return real_git(repo, *args)
        with mock.patch.object(wt, "git", spy):
            code, out, receipt = self.retire(str(path), "--apply")
        self.assertEqual(code, 0, out)
        self.assertFalse(path.exists())
        self.assertTrue(receipt["applied"])
        removes = [c for c in calls if c[:2] == ("worktree", "remove")]
        self.assertEqual(len(removes), 1)
        self.assertNotIn("--force", removes[0])
        self.assertNotIn("-f", removes[0])
        self.assertFalse(any(c[:1] == ("branch",) for c in calls))
        self.assertIn("done", sh(self.main, "branch", "--list", "done"))

    def test_default_receipt_lives_in_the_common_git_dir(self):
        path = self.allocate("r")
        self.age(path)
        code, out, _ = self.run_tool("retire", str(path))
        self.assertEqual(code, 0)
        receipts = list((self.main / ".git" / "splice87-worktrees" / "receipts").glob("retire-*-dryrun.json"))
        self.assertEqual(len(receipts), 1)

    # retire: every gate ----------------------------------------------------------------------------------------------
    def assert_skipped(self, path, fragment, *extra):
        code, out, receipt = self.retire(str(path), "--apply", *extra)
        self.assertEqual(code, wt.SKIP_EXIT, out)
        self.assertTrue(Path(path).is_dir())
        self.assertEqual(receipt["retired"], [])
        self.assertIn(fragment, receipt["skipped"][0]["why"])

    def test_main_checkout_is_never_retired(self):
        self.assert_skipped(self.main, "main checkout")

    def test_unregistered_path_is_skipped(self):
        other = self.tmp / "plain"
        other.mkdir()
        self.assert_skipped(other, "not a registered worktree")

    def test_tracked_change_blocks(self):
        path = self.allocate("dirty")
        (path / "README").write_text("changed\n")
        self.age(path)
        self.assert_skipped(path, "tracked change")

    def test_untracked_file_blocks(self):
        path = self.allocate("untracked")
        (path / "notes.txt").write_text("keep me\n")
        self.age(path)
        self.assert_skipped(path, "untracked")

    def test_ignored_non_cache_blocks_but_caches_do_not(self):
        path = self.allocate("ignored")
        (path / "__pycache__").mkdir()
        (path / "__pycache__" / "m.cpython-311.pyc").write_bytes(b"x")
        self.age(path)
        self.assertEqual(self.state(path)["state"], "RETIREABLE")
        (path / "render.log").write_text("evidence\n")
        self.age(path)
        self.assert_skipped(path, "ignored non-cache files: render.log")

    def test_unpushed_commit_blocks_and_pushed_commit_passes(self):
        path = self.allocate("work")
        self.commit(path)
        self.age(path)
        info = self.state(path)
        self.assertEqual((info["ahead"], info["unique"], info["on_remote"]), (1, 1, []))
        self.assert_skipped(path, "exist nowhere else")
        sh(path, "push", "-q", "origin", "work")
        self.age(path)
        info = self.state(path)
        self.assertEqual(info["on_remote"], ["origin/work"])
        code, out, receipt = self.retire(str(path), "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("remote branch origin/work", receipt["retired"][0]["preserved_by"])

    def test_patch_equivalent_in_upstream_passes(self):
        path = self.allocate("landed")
        self.commit(path, "g.txt", "same\n")
        (self.main / "g.txt").write_text("same\n")                     # the same patch lands on main separately
        sh(self.main, "add", "g.txt")
        sh(self.main, "commit", "-qm", "land g")
        sh(self.main, "push", "-q", "origin", "main")
        self.age(path)
        info = self.state(path)
        self.assertEqual((info["ahead"], info["unique"], info["on_remote"]), (1, 0, []))
        self.assertEqual(info["state"], "RETIREABLE")
        code, out, receipt = self.retire(str(path), "--apply")
        self.assertEqual(code, 0, out)
        self.assertIn("patch-equivalent", receipt["retired"][0]["preserved_by"])

    def test_patch_equivalence_does_not_cover_merge_only_changes(self):
        path = self.allocate("merge-candidate")
        side = self.allocate("side")
        self.commit(path, "one.txt")
        self.commit(side, "two.txt")
        sh(self.main, "cherry-pick", "merge-candidate", "side")
        sh(self.main, "push", "-q", "origin", "main")
        sh(path, "merge", "--no-ff", "--no-commit", "side")
        (path / "resolution.txt").write_text("only in the merge\n")
        sh(path, "add", "resolution.txt")
        sh(path, "commit", "-qm", "merge with unique resolution")
        self.age(path)
        info = self.state(path)
        self.assertEqual(info["unique"], 0)
        self.assert_skipped(path, "exist nowhere else")
        bundle = self.tmp / "merge.bundle"
        sh(self.main, "bundle", "create", str(bundle), "merge-candidate")
        code, out, receipt = self.retire(str(path), "--apply", "--bundle", str(bundle))
        self.assertEqual(code, 0, out)
        self.assertIn("bundle", receipt["retired"][0]["preserved_by"])

    def test_bundle_must_verify_and_contain_head(self):
        path = self.allocate("bundled")
        self.commit(path)
        other = self.allocate("other")
        self.commit(other, "h.txt")
        self.age(path)
        self.age(other)
        wrong = self.tmp / "other.bundle"
        sh(self.main, "bundle", "create", str(wrong), "other")
        self.assert_skipped(path, "exist nowhere else", "--bundle", str(wrong))
        bad = self.tmp / "bad.bundle"
        bad.write_text("not a bundle\n")
        code, _, err = self.run_tool("retire", str(path), "--bundle", str(bad), "--apply")
        self.assertEqual(code, 1)
        self.assertIn("does not verify", err)
        self.assertTrue(path.is_dir())
        good = self.tmp / "bundled.bundle"
        sh(self.main, "bundle", "create", str(good), "bundled")
        code, out, receipt = self.retire(str(path), "--bundle", str(good), "--apply")
        self.assertEqual(code, 0, out)
        self.assertFalse(path.exists())
        self.assertIn("bundle", receipt["retired"][0]["preserved_by"])

    def test_process_cwd_inside_blocks_and_unknown_processes_block(self):
        path = self.allocate("busy")
        self.age(path)
        with mock.patch.object(wt, "process_cwds", lambda: [str(path / "sub")]):
            self.assertEqual(self.state(path)["state"], "ACTIVE")
            self.assert_skipped(path, "cwd inside")
        with mock.patch.object(wt, "process_cwds", lambda: None):
            self.assert_skipped(path, "process check unavailable")

    def test_recent_modification_blocks(self):
        path = self.allocate("fresh")
        self.assertEqual(self.state(path)["state"], "ACTIVE")
        self.assert_skipped(path, "modified within 24h")
        code, out, _ = self.retire(str(path), "--min-age-hours", "0")
        self.assertEqual(code, 0, out)

    def test_locked_and_pathfinder_claimed_are_kept(self):
        path = self.allocate("locked")
        sh(self.main, "worktree", "lock", "--reason", "in use", str(path))
        self.age(path)
        self.assert_skipped(path, "locked")
        claimed = self.main / ".pathfinder" / "worktrees" / "T-1"
        sh(self.main, "worktree", "add", "-q", "-b", "ticket/T-1-x", str(claimed))
        sh(self.main, "update-ref", "refs/pathfinder/claims/T-1", "HEAD")
        self.age(claimed)
        self.assert_skipped(claimed, "pathfinder claim T-1")

    def test_all_retireable_retires_only_retireable(self):
        done = self.allocate("done")
        busy = self.allocate("busy")
        (busy / "wip.txt").write_text("x\n")
        self.age(done)
        self.age(busy)
        code, out, receipt = self.retire("--all-retireable", "--apply")
        self.assertEqual(code, 0, out)
        self.assertEqual([r["path"] for r in receipt["retired"]], [str(done)])
        self.assertFalse(done.exists())
        self.assertTrue(busy.is_dir())

    def test_completed_retirement_requires_explicit_mark_and_normal_gates(self):
        complete = self.allocate("complete")
        incomplete = self.allocate("incomplete")
        self.assertEqual(self.run_tool("complete", str(complete))[0], 0)
        self.age(complete)
        self.age(incomplete)
        with mock.patch.object(wt, "process_cwds", lambda: [str(complete)]):
            _, out, receipt = self.retire("--completed", "--apply")
        self.assertEqual(receipt["retired"], [])
        self.assertIn("cwd inside", out)
        _, _, receipt = self.retire("--completed")
        self.assertEqual([r["path"] for r in receipt["retired"]], [str(complete)])
        self.assertTrue(complete.is_dir())
        self.assertEqual(self.retire("--completed", "--apply")[0], 0)
        self.assertFalse(complete.exists())
        self.assertTrue(incomplete.is_dir())

    def test_adopt_registers_only_clean_idle_managed_worktrees(self):
        path = self.managed / "legacy"
        sh(self.main, "worktree", "add", "-b", "legacy", str(path), "origin/main")
        self.assertEqual(self.run_tool("complete", str(path))[0], 1)
        with mock.patch.object(wt, "process_cwds", lambda: [str(path)]):
            self.assertEqual(self.run_tool("complete", str(path), "--adopt")[0], 1)
        (path / "local.txt").write_text("keep my work")
        self.assertEqual(self.run_tool("complete", str(path), "--adopt")[0], 1)
        (path / "local.txt").unlink()
        tracked = sh(path, "ls-files").splitlines()[0]
        for hide, show in (("--skip-worktree", "--no-skip-worktree"), ("--assume-unchanged", "--no-assume-unchanged")):
            sh(path, "update-index", hide, tracked)
            self.assertEqual(self.run_tool("complete", str(path), "--adopt")[0], 1, hide)
            sh(path, "update-index", show, tracked)
        self.assertEqual(self.run_tool("complete", str(path), "--adopt")[0], 0)
        self.assertTrue(self.state(path)["owner"]["adopted"])
        self.assertTrue(path.is_dir())
        self.age(path)
        self.assertEqual(self.retire("--completed", "--apply")[0], 0)
        self.assertFalse(path.exists())

    def test_completed_retirement_refuses_new_head_and_cleared_marker(self):
        path = self.allocate("changed")
        self.assertEqual(self.run_tool("complete", str(path))[0], 0)
        self.commit(path)
        sh(path, "push", "-q", "origin", "changed")
        self.age(path)
        _, out, receipt = self.retire("--completed", "--apply")
        self.assertIn("completion record does not match", out)
        self.assertEqual(receipt["retired"], [])
        self.assertTrue(path.is_dir())
        self.assertEqual(self.run_tool("complete", str(path))[0], 0)
        self.assertEqual(self.run_tool("complete", str(path), "--clear")[0], 0)
        self.assertEqual(self.retire("--completed", "--apply")[2]["retired"], [])
        self.assertTrue(path.is_dir())

    def test_completion_and_queued_retirement_require_attached_branch(self):
        path = self.allocate("detach")
        self.assertEqual(self.run_tool("complete", str(path))[0], 0)
        sh(path, "switch", "--detach")
        self.age(path)
        code, _, err = self.run_tool("complete", str(path))
        self.assertEqual(code, 1)
        self.assertIn("attached branch", err)
        private = Path(sh(path, "rev-parse", "--absolute-git-dir"))
        marker = private / wt.COMPLETION_FILE
        record = json.loads(marker.read_text())
        record["branch"] = None
        marker.write_text(json.dumps(record))
        _, _, receipt = self.retire("--completed", "--apply")
        self.assertEqual(receipt["retired"], [])
        self.assertTrue(path.is_dir())

    def test_pathfinder_worktrees_kept_without_claim_ref(self):
        unclaimed = self.main / ".pathfinder" / "worktrees" / "T-2"
        sh(self.main, "worktree", "add", "-q", "-b", "plain-name", str(unclaimed), "origin/main")
        ticket = self.tmp / "elsewhere"
        sh(self.main, "worktree", "add", "-q", "-b", "ticket/T-3-y", str(ticket), "origin/main")
        for path in (unclaimed, ticket):
            self.age(path)
        self.assertIn("pathfinder claim T-2 (no claim ref)", self.state(unclaimed)["state"])
        self.assert_skipped(unclaimed, "pathfinder claim T-2")
        self.assert_skipped(ticket, "pathfinder claim branch ticket/T-3-y")

    def test_pathfinder_worktrees_kept_in_a_bare_repository(self):
        bare = self.tmp / "bare.git"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.origin), str(bare)], check=True)
        claimed = self.tmp / "bare-wts" / ".pathfinder" / "worktrees" / "T-4"
        sh(bare, "worktree", "add", "-q", "-b", "w4", str(claimed), "main")
        ticket = self.tmp / "bare-ticket"
        sh(bare, "worktree", "add", "-q", "-b", "ticket/T-5-z", str(ticket), "main")
        for path in (claimed, ticket):
            self.age(path)
        for path, fragment in ((claimed, "pathfinder claim T-4"), (ticket, "pathfinder claim branch ticket/T-5-z")):
            receipt = self.tmp / "bare-receipt.json"
            code, out, err = self.run_tool("retire", str(path), "--apply", "--receipt", str(receipt), repo=bare)
            self.assertEqual(code, wt.SKIP_EXIT, out + err)
            self.assertTrue(path.is_dir())
            self.assertIn(fragment, json.loads(receipt.read_text())["skipped"][0]["why"])

    def test_unmounted_volume_is_unavailable_and_never_pruned(self):
        volume = self.volumes / "External"
        volume.mkdir(parents=True)
        offline = volume / "wt"
        sh(self.main, "worktree", "add", "-q", "-b", "offline", str(offline), "origin/main")
        gone = self.allocate("gone")
        shutil.rmtree(volume)                                      # the volume is "unplugged"
        shutil.rmtree(gone)
        self.assertTrue(self.state(offline)["state"].startswith("UNAVAILABLE"))
        self.assertEqual(self.state(gone)["state"], "MISSING")
        code, _, err = self.run_tool("prune")
        self.assertEqual(code, 1)
        self.assertIn("not mounted", err)
        self.assertEqual(len(wt.registered(self.main)), 3)       # nothing pruned
        sh(self.main, "worktree", "lock", "--reason", "offline volume", str(offline))
        code, out, err = self.run_tool("prune")
        self.assertEqual(code, 0, out + err)
        paths = [os.path.realpath(e["worktree"]) for e in wt.registered(self.main)]
        self.assertIn(os.path.realpath(offline), paths)
        self.assertNotIn(str(gone), paths)

    def test_absent_top_level_folder_counts_as_unavailable(self):
        self.assertEqual(wt.unavailable_volume("/no-such-top-level-s87/x/y"), "/no-such-top-level-s87")
        self.assertIsNone(wt.unavailable_volume(str(self.tmp / "missing-but-local")))

    # budget --------------------------------------------------------------------------------------------------------
    def test_budget_exit_code(self):
        self.allocate("a")
        self.allocate("b")
        self.assertEqual(self.run_tool("list")[0], 0)
        with mock.patch.dict(os.environ, {"SPLICE87_WORKTREE_BUDGET": "1"}):
            code, _, err = self.run_tool("list")
        self.assertEqual(code, wt.BUDGET_EXIT)
        self.assertIn("exceed the budget of 1", err)
        self.assertIn("retire --all-retireable", err)

    def test_temp_dir_worktree_breaks_budget(self):
        sh(self.main, "worktree", "add", "-q", "-b", "stray", str(self.fake_tmp / "stray"))
        code, out, err = self.run_tool("list", "--json")
        self.assertEqual(code, wt.BUDGET_EXIT)
        self.assertIn("temporary directory", err)
        self.assertEqual(json.loads(out)["count"], 1)

    # prune ---------------------------------------------------------------------------------------------------------
    def test_prune_only_missing(self):
        gone = self.allocate("gone")
        kept = self.allocate("kept")
        shutil.rmtree(gone)
        self.assertEqual(self.state(gone)["state"], "MISSING")
        code, out, _ = self.run_tool("prune", "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn(f"would prune {gone}", out)
        self.assertEqual(len(wt.registered(self.main)), 3)
        code, out, _ = self.run_tool("prune")
        self.assertEqual(code, 0, out)
        self.assertIn("pruned 1", out)
        paths = [os.path.realpath(e["worktree"]) for e in wt.registered(self.main)]
        self.assertNotIn(str(gone), paths)
        self.assertIn(str(kept), paths)
        self.assertIn("gone", sh(self.main, "branch", "--list", "gone"))
        self.assertEqual(self.run_tool("prune")[1].strip(), "nothing to prune")


if __name__ == "__main__":
    unittest.main()
