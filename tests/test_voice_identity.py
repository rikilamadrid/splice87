#!/usr/bin/env python3
"""scripts/voice_identity.py: the persistent voice identity registry. Synthetic placeholder bytes only.

    python3 tests/test_voice_identity.py
"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import voice_identity as vi  # noqa: E402

PROMPT = "Adult man in his thirties, medium-low pitch, brisk pace, nervous inventor, warm, not childish."


def cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = vi.main([str(a) for a in args])
    return rc, out.getvalue() + err.getvalue()


class Registry(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="s87-voice-id-"))
        self.reg = self.dir / "voices.json"
        (self.dir / "refs").mkdir()
        self.ref = self.dir / "refs" / "char-a-A.wav"
        self.ref.write_bytes(b"RIFF placeholder reference A")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def add(self, *extra, voice_id="char-a-A", ref=None):
        return cli("add", "--registry", self.reg, "--id", voice_id, "--role", "Character A", "--origin", "designed",
                   "--engine", "example-tts-design", "--model-repo", "example-org/example-tts",
                   "--model-revision", "0123abcd", "--licence", "Apache-2.0", "--reference", ref or self.ref,
                   "--transcript", "Hello, I build things that almost work.", "--design-prompt", PROMPT,
                   "--seed", "52", "--param", "temperature=0.8", "--param", "language=english", *extra)

    def test_add_records_hash_relative_path_and_params(self):
        rc, out = self.add()
        self.assertEqual(rc, 0, out)
        data = json.loads(self.reg.read_text())
        self.assertEqual(data["schema"], vi.SCHEMA)
        v = data["voices"]["char-a-A"]
        self.assertEqual(v["reference"]["path"], "refs/char-a-A.wav")
        self.assertEqual(v["reference"]["sha256"], vi.sha256(self.ref))
        self.assertEqual(v["params"], {"temperature": 0.8, "language": "english"})
        self.assertEqual(v["seed"], 52)
        self.assertEqual(v["model"], {"repo": "example-org/example-tts", "revision": "0123abcd"})
        self.assertEqual(v["design_prompt"], PROMPT)

    def test_duplicate_is_refused_without_replace(self):
        self.add()
        rc, out = self.add()
        self.assertEqual(rc, 2)
        self.assertIn("already registered", out)

    def test_missing_reference_is_refused(self):
        rc, out = self.add(ref=self.dir / "nope.wav")
        self.assertEqual(rc, 2)
        self.assertIn("not found", out)

    def test_human_voice_needs_a_consent_record(self):
        rc, out = cli("add", "--registry", self.reg, "--id", "char-b-H", "--role", "Character B", "--origin", "human",
                      "--engine", "studio-recording", "--model-repo", "-", "--model-revision", "-",
                      "--licence", "performer-agreement", "--reference", self.ref, "--transcript", "Hi.")
        self.assertEqual(rc, 2)
        self.assertIn("consent", out)
        rc, out = cli("add", "--registry", self.reg, "--id", "char-b-H", "--role", "Character B", "--origin", "human",
                      "--engine", "studio-recording", "--model-repo", "-", "--model-revision", "-",
                      "--licence", "performer-agreement", "--reference", self.ref, "--transcript", "Hi.",
                      "--consent-record", "private:consent/char-b-H")
        self.assertEqual(rc, 0, out)

    def test_verify_detects_missing_and_changed_references(self):
        self.add()
        rc, out = cli("verify", "--registry", self.reg)
        self.assertEqual(rc, 0, out)
        self.ref.write_bytes(b"RIFF different bytes")
        rc, out = cli("verify", "--registry", self.reg)
        self.assertEqual(rc, 1)
        self.assertIn("hash mismatch", out)
        self.ref.unlink()
        results = vi.verify(self.reg)
        self.assertEqual(results[0]["problem"], "missing")

    def test_registry_moves_with_its_folder(self):
        self.add()
        moved = Path(tempfile.mkdtemp(prefix="s87-voice-moved-")) / "prod"
        try:
            shutil.copytree(self.dir, moved)
            rc, out = cli("verify", "--registry", moved / "voices.json")
            self.assertEqual(rc, 0, out)
        finally:
            shutil.rmtree(moved.parent, ignore_errors=True)

    def test_approve_binds_to_hash_and_is_refused_when_reference_changed(self):
        self.add()
        rc, out = cli("approve", "--registry", self.reg, "--id", "char-a-A", "--by", "Director", "--scope", "casting")
        self.assertEqual(rc, 0, out)
        v = json.loads(self.reg.read_text())["voices"]["char-a-A"]
        self.assertEqual(v["approvals"][0]["reference_sha256"], v["reference"]["sha256"])
        self.assertEqual(v["approvals"][0]["scope"], "casting")
        self.ref.write_bytes(b"RIFF tampered")
        rc, out = cli("approve", "--registry", self.reg, "--id", "char-a-A", "--by", "Director", "--scope", "ep2")
        self.assertEqual(rc, 1)
        self.assertIn("refused", out)

    def test_replace_keeps_history_and_drops_approvals_for_new_bytes(self):
        self.add()
        cli("approve", "--registry", self.reg, "--id", "char-a-A", "--by", "Director", "--scope", "casting")
        new_ref = self.dir / "refs" / "char-a-A-v2.wav"
        new_ref.write_bytes(b"RIFF placeholder reference A v2")
        rc, out = self.add("--replace", ref=new_ref)
        self.assertEqual(rc, 0, out)
        v = json.loads(self.reg.read_text())["voices"]["char-a-A"]
        self.assertEqual(v["approvals"], [])
        self.assertEqual(len(v["history"]), 1)
        self.assertEqual(v["history"][0]["approvals"][0]["scope"], "casting")
        rc, out = cli("list", "--registry", self.reg)
        self.assertIn("not approved", out)

    def test_show_and_list(self):
        self.add()
        self.add(voice_id="char-a-B")
        rc, out = cli("list", "--registry", self.reg, "--json")
        self.assertEqual(rc, 0)
        self.assertEqual([v["id"] for v in json.loads(out)], ["char-a-A", "char-a-B"])
        rc, out = cli("show", "--registry", self.reg, "--id", "char-a-A")
        self.assertEqual(rc, 0)
        self.assertIn("seed       52", out)
        rc, out = cli("show", "--registry", self.reg, "--id", "ghost")
        self.assertEqual(rc, 2)

    def test_foreign_json_is_not_treated_as_a_registry(self):
        self.reg.write_text('{"something": "else"}')
        rc, out = cli("list", "--registry", self.reg)
        self.assertEqual(rc, 2)
        self.assertIn("not a", out)


if __name__ == "__main__":
    unittest.main()
