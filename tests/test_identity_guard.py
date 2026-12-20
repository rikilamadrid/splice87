#!/usr/bin/env python3
"""tools/identity_guard.py: only the owner's GitHub noreply (and GitHub bot/merge addresses) may be published."""
import contextlib, io, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import identity_guard as ig  # noqa: E402


class Guard(unittest.TestCase):
    def repo(self, email):
        d = tempfile.mkdtemp(prefix="s87-guard-test-")
        self.addCleanup(shutil.rmtree, d, True)
        env = dict(os.environ, GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email, GIT_AUTHOR_NAME="x", GIT_COMMITTER_NAME="x")
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(["git", "-C", d, "commit", "-q", "--allow-empty", "-m", "c"], check=True, env=env)
        return d

    def test_allowed(self):
        self.assertTrue(ig.allowed("6415272+rikilamadrid@users.noreply.github.com"))
        self.assertTrue(ig.allowed("noreply@github.com"))
        self.assertTrue(ig.allowed("49699333+dependabot[bot]@users.noreply.github.com"))
        for bad in ("someone@example.com", "person@example.org", "999+other@users.noreply.github.com"):
            self.assertFalse(ig.allowed(bad), bad)

    def test_violation_found_and_clean_passes(self):
        violations = ig.violations("HEAD", repo=self.repo("person@example.com"))
        self.assertEqual(len(violations), 1)
        self.assertIn("author, committer", violations[0])
        self.assertNotIn("person@example.com", violations[0])
        self.assertEqual(ig.violations("HEAD", repo=self.repo("6415272+rikilamadrid@users.noreply.github.com")), [])


    # Published exceptions: exact sha, exact role, nothing else.
    SHA = "cab5eb196112c9be4086a5dbdd7ec5fe90702eaf"
    BAD = "person@example.com"

    def test_exception_list_covers_only_the_owner_approved_sha_and_roles(self):
        self.assertEqual(ig.PUBLISHED_EXCEPTIONS, {
            self.SHA: ("author",),
            "3470010a010c4b3fc171110e167af24507354acc": ("author",),
            "0c9589ff11acc6ce53e6764ec0699c21047bdc53": ("author",),
            "349c0b31789ce9c7730086ef8d05f6d4fedc362d": ("author",),
            "b6e88a2ab1ea84f22964c1fca63da97f77836013": ("committer",),
            "c9f85bc29e93a899e45e1fd3a9274d495d46cb0e": ("committer",),
            "c6f28e08ac0b7e59ea2a4c97ccb2425a73947b16": ("committer",),
            "35d991197f391e643e5b466849bfcea64a556d83": ("committer",),
            "8402a0c3bf15bd7ac75dc681fa1199217d47dc31": ("committer",),
            "610c237780daccb01a81b63e85baf5b5a663f8cc": ("committer",),
            "f6d88f75115e6353ef63fcd5c0ccda825c794cdd": ("committer",),
            "d538bb1ec0f8687380e9574ef8d94dd9de0bc639": ("committer",),
            "9632d72a05b19f979f7b2238d6794ae7d8639aa8": ("committer",),
            "aa264019356b677fb652720e6c368eb72c21c3a0": ("author",),
            "13b4b5a32fe9648597a6c60f507309985699d0fc": ("author",),
        })

    def test_exception_covers_only_that_sha_and_role(self):
        self.assertEqual(ig.bad_roles(self.SHA, self.BAD, "noreply@github.com"), [])
        self.assertEqual(ig.bad_roles(self.SHA.upper(), self.BAD, "noreply@github.com"), [])
        self.assertEqual(ig.bad_roles(self.SHA, self.BAD, self.BAD), [f"committer {self.BAD}"])
        self.assertEqual(ig.bad_roles("0" * 40, self.BAD, "noreply@github.com"), [f"author {self.BAD}"])
        self.assertEqual(ig.bad_roles(self.SHA[:7], self.BAD, "noreply@github.com"), [f"author {self.BAD}"])

    def test_exception_in_a_real_history(self):
        d = self.repo(self.BAD)
        sha = subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(len(ig.violations("HEAD", repo=d, exceptions={})), 1)
        only_author = ig.violations("HEAD", repo=d, exceptions={sha: ("author",)})
        self.assertEqual(len(only_author), 1)
        self.assertIn("committer identity", only_author[0])
        self.assertNotIn(self.BAD, only_author[0])
        self.assertNotIn("author", only_author[0].split(": ", 1)[1].replace("committer", ""))
        self.assertEqual(ig.violations("HEAD", repo=d, exceptions={sha: ("author", "committer")}), [])

    def test_owner_only_rejects_github_service_in_either_new_commit_role(self):
        for pair in ((ig.OWNER_NOREPLY, "noreply@github.com"), ("noreply@github.com", ig.OWNER_NOREPLY)):
            with self.subTest(pair=pair):
                row = f"{'f' * 40}\t{pair[0]}\t{pair[1]}"
                with mock.patch.object(ig, "git", return_value=row):
                    self.assertEqual(ig.violations("HEAD"), [])
                    self.assertEqual(len(ig.violations("HEAD", exceptions={}, owner_only=True)), 1)

    def test_historical_audit_never_prints_unapproved_email(self):
        output = io.StringIO()
        with mock.patch.object(ig, "git", return_value=self.BAD), contextlib.redirect_stdout(output):
            self.assertEqual(ig.main(["--audit"]), 0)
        self.assertIn("[redacted]", output.getvalue())
        self.assertNotIn(self.BAD, output.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=1)
