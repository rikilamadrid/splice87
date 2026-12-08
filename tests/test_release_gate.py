#!/usr/bin/env python3
"""Release gate (tools/release.py): pure gate logic. Standard library only; no git or network."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import release as R  # noqa: E402

SKILL = 'metadata:\n  version: "1.13.0"\n'
LOG = "# Changelog\n\n## Unreleased\n\n## 1.13.0 — 2026-12-02\n"


class Gates(unittest.TestCase):
    def test_contents_pass_only_when_everything_matches(self):
        self.assertEqual(R.check_contents("1.13.0", SKILL, LOG, True), [])
        self.assertTrue(R.check_contents("1.13.0", SKILL.replace("1.13.0", "1.12.1"), LOG, True))
        self.assertTrue(R.check_contents("1.13.0", SKILL, LOG.replace("## 1.13.0", "## 1.12.1"), True))
        self.assertTrue(R.check_contents("1.13.0", SKILL, LOG, False))
        self.assertTrue(R.check_contents("1.13.0", None, None, False))

    def test_ci_must_be_complete_and_green(self):
        ok = {"name": "skill", "status": "completed", "conclusion": "success"}
        self.assertEqual(R.check_runs_ok([ok, dict(ok, name="secrets")]), [])
        self.assertTrue(R.check_runs_ok([]))
        self.assertTrue(R.check_runs_ok([ok, {"name": "skill", "status": "in_progress", "conclusion": None}]))
        self.assertTrue(R.check_runs_ok([ok, dict(ok, conclusion="failure")]))
        self.assertIn("macos-render", R.check_runs_ok([ok, dict(ok, name="secrets")], R.RELEASE_CHECKS)[0])
        full = [dict(ok,name=name) for name in R.RELEASE_CHECKS]
        self.assertEqual(R.check_runs_ok(full, R.RELEASE_CHECKS), [])
        self.assertTrue(R.check_runs_ok([dict(row, conclusion="skipped") for row in full], R.RELEASE_CHECKS))

    def test_tag_format(self):
        self.assertEqual(R.version_of("v1.13.0"), "1.13.0")
        for bad in ("1.13.0", "v1.13", "v1.13.0-rc1"):
            with self.assertRaises(R.Gate):
                R.version_of(bad)

    def test_release_tagger_must_be_the_approved_account_identity(self):
        with mock.patch.object(R, "git", return_value="Owner <local@example.com> 123 -0800"):
            with self.assertRaises(R.Gate) as error:
                R.check_local_tagger(".")
            self.assertNotIn("local@example.com", str(error.exception))
        with mock.patch.object(R, "git", return_value="Owner <6415272+rikilamadrid@users.noreply.github.com> 123 -0800"):
            R.check_local_tagger(".")

    def test_promotion_uses_exact_ancestry_checked_push_and_checks_both_identity_roles(self):
        base, head = "b" * 40, "a" * 40
        pr = dict(state="OPEN", isDraft=False, headRefOid=head, baseRefName="main")
        git_calls = []
        def fake_git(repo, *args, check=True):
            git_calls.append(args)
            return {("rev-parse","origin/main"): base, ("rev-parse","HEAD"): head,
                    ("ls-remote","--heads","origin","main"): head+"\trefs/heads/main"}.get(args,"")
        with mock.patch.object(R, "git", side_effect=fake_git), \
                mock.patch.object(R, "run", return_value=mock.Mock(returncode=0)), \
                mock.patch.object(R, "gh_json", side_effect=[pr, {"nameWithOwner":"x/y"}]), \
                mock.patch.object(R, "release_ci") as ci, \
                mock.patch.object(R, "check_identities") as identities, \
                mock.patch.object(R, "file_at", side_effect=[SKILL, LOG, "notes"]):
            R.promote("v1.13.0", 1, head, base, ".")
        ci.assert_called_once_with(".", "x/y", head, pr=1)
        identities.assert_called_once_with(".", f"{base}..{head}")
        self.assertIn(("push","--quiet","origin",f"{head}:refs/heads/main"),git_calls)


class WorkflowAttempts(unittest.TestCase):
    sha = "a" * 40

    def setUp(self):
        self.pr_run = dict(path=".github/workflows/validate.yml", event="pull_request", head_sha=self.sha,
                           id=592, run_number=12, run_attempt=2, workflow_id=88, head_branch="release",
                           status="completed", conclusion="success",
                           pull_requests=[dict(number=107, head={"sha": self.sha}, base={"ref": "main"})])
        self.jobs = [dict(name=name, run_id=592, run_attempt=2, head_sha=self.sha,
                          status="completed", conclusion="success") for name in sorted(R.RELEASE_CHECKS)]

    def evaluate(self, runs, jobs=None, pr=107, confirm=None):
        def pages(key, rows):
            return [{key: rows[:1], "total_count": len(rows)}, {key: rows[1:], "total_count": len(rows)}]

        listing = pages("workflow_runs", runs)
        responses = [listing, pages("jobs", self.jobs if jobs is None else jobs),
                     pages("workflow_runs", runs if confirm is None else confirm)]
        with mock.patch.object(R, "gh_json", side_effect=responses) as api:
            result = R.release_ci(".", "owner/repo", self.sha, pr=pr)
        requests = [call.args[-1] for call in api.call_args_list]
        self.assertIn(f"event={'push' if pr is None else 'pull_request'}&head_sha={self.sha}", requests[0])
        self.assertEqual("&branch=main" in requests[0], pr is None)
        self.assertEqual(requests[1], "repos/owner/repo/actions/runs/592/attempts/2/jobs?per_page=100")
        self.assertEqual(requests[2], requests[0])
        return result

    def test_only_newest_run_and_its_current_attempt_can_pass(self):
        old = dict(self.pr_run, run_number=10, id=590, conclusion="cancelled")
        other = dict(self.pr_run, run_number=14, id=594,
                     pull_requests=[dict(number=108, head={"sha": self.sha}, base={"ref": "main"})])
        self.assertIn("run 592 attempt 2", self.evaluate([self.pr_run, other, old]))
        for changes, error in [({"status": "in_progress", "conclusion": None}, R.PendingCI),
                               ({"conclusion": "cancelled"}, R.Gate), ({"conclusion": "failure"}, R.Gate)]:
            with self.subTest(changes=changes), self.assertRaises(error):
                self.evaluate([dict(self.pr_run, **changes), dict(old, conclusion="success")])

    def test_push_is_only_eligible_on_main_and_pr_must_be_identifiable(self):
        push = dict(self.pr_run, event="push", head_branch="main", pull_requests=[])
        self.assertIn("push run", self.evaluate([push], pr=None))
        for rows, pr in [([self.pr_run], None), ([dict(push, head_branch="release")], None), ([push], 107),
                         ([dict(self.pr_run, pull_requests=[])], 107),
                         ([dict(self.pr_run, head_sha="b"*40)], 107),
                         ([dict(self.pr_run, path=".github/workflows/other.yml")], 107)]:
            with self.subTest(rows=rows, pr=pr), self.assertRaises(R.Gate):
                self.evaluate(rows, pr=pr)
        with self.assertRaises(R.PendingCI):
            self.evaluate([], pr=None)

    def test_current_jobs_fail_closed_if_missing_failed_or_from_another_attempt(self):
        for jobs in [self.jobs[:-1], [*self.jobs[:-1], dict(self.jobs[-1], conclusion="cancelled")],
                     [*self.jobs[:-1], dict(self.jobs[-1], run_attempt=1)],
                     [*self.jobs[:-1], dict(self.jobs[-1], run_id=591)],
                     [*self.jobs[:-1], dict(self.jobs[-1], head_sha="b"*40)],
                     [*self.jobs, self.jobs[0]]]:
            with self.subTest(jobs=jobs), self.assertRaises(R.Gate):
                self.evaluate([self.pr_run], jobs=jobs)

    def test_reselection_and_truncated_or_ambiguous_listing_block(self):
        with self.assertRaises(R.PendingCI):
            self.evaluate([self.pr_run], confirm=[dict(self.pr_run, run_attempt=3)])
        with self.assertRaises(R.Gate):
            self.evaluate([self.pr_run, dict(self.pr_run, id=593)])
        with mock.patch.object(R, "gh_json", return_value=[dict(total_count=1001, workflow_runs=[self.pr_run])]):
            with self.assertRaises(R.Gate):
                R.release_ci(".", "owner/repo", self.sha, pr=107)

    def test_post_promotion_asks_for_main_push(self):
        info = dict(state="MERGED", baseRefName="main", mergeCommit={"oid": self.sha})
        with mock.patch.object(R, "git"), mock.patch.object(R, "run", return_value=mock.Mock(returncode=0)), \
                mock.patch.object(R, "gh_json", side_effect=[info, {"nameWithOwner": "x/y"}]), \
                mock.patch.object(R, "release_ci", side_effect=R.PendingCI("awaiting push")) as ci:
            with self.assertRaises(R.PendingCI):
                R.check("v1.13.0", 107, ".")
        ci.assert_called_once_with(".", "x/y", self.sha)


class PublishInAWorktree(unittest.TestCase):
    def test_release_notes_file_is_written_outside_the_checkout(self):
        """In a git worktree `.git` is a file; the notes must never be written inside it."""
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / "wt"
            repo.mkdir()
            (repo / ".git").write_text("gitdir: /elsewhere\n")
            seen = {}

            def fake_run(cmd, repo_, check=True):
                if cmd[:3] == ["gh", "release", "create"]:
                    notes = Path(cmd[cmd.index("--notes-file") + 1])
                    seen["path"], seen["text"] = notes, notes.read_text()
                return mock.Mock(returncode=0, stdout="", stderr="")

            def fake_git(repo_, *args, check=True):
                if args[:1] == ("rev-parse",):
                    return "a" * 40
                if args[:1] == ("ls-remote",):
                    return "a" * 40 + "\trefs/tags/v9.9.9^{}"
                return ""

            with mock.patch.object(R, "check", return_value=("a" * 40, "9.9.9", [])), \
                    mock.patch.object(R, "run", fake_run), mock.patch.object(R, "git", fake_git), \
                    mock.patch.object(R, "check_local_tagger"), \
                    mock.patch.object(R, "file_at", return_value="# notes\n"):
                R.publish("v9.9.9", 1, str(repo))
            self.assertEqual(seen["text"], "# notes\n")
            self.assertNotIn(str(repo), str(seen["path"]))
            self.assertFalse(seen["path"].exists())          # the temporary folder is gone afterwards


if __name__ == "__main__":
    unittest.main()
