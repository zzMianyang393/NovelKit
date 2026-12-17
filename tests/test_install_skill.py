"""Portable skill installation is explicit and preserves existing local skills."""
import tempfile
import unittest
from pathlib import Path

from novelkit import install_skill as sk


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "novelkit").mkdir()
        (self.root / "AGENTS.md").write_text("rules", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_dry_run_install_and_idempotence(self):
        r = sk.install(self.root, "codex")
        target = Path(r["path"])
        self.assertEqual(r["status"], "would_install")
        self.assertFalse(target.exists())
        self.assertEqual(sk.install(self.root, "codex", apply=True)["status"], "installed")
        self.assertEqual(target.read_bytes(), sk.SOURCE.read_bytes())
        self.assertEqual(sk.install(self.root, "codex", apply=True)["status"], "current")

    def test_existing_skill_requires_explicit_replace_and_backup(self):
        target = self.root / ".workbuddy" / "skills" / "novel-studio" / "SKILL.md"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old")
        self.assertEqual(sk.install(self.root, "workbuddy", apply=True)["status"], "conflict")
        self.assertEqual(target.read_bytes(), b"old")
        result = sk.install(self.root, "workbuddy", apply=True, replace=True)
        self.assertEqual(result["status"], "replaced")
        self.assertEqual(Path(result["backup"]).read_bytes(), b"old")
        target.write_bytes(b"new local edit")
        with self.assertRaises(ValueError):
            sk.install(self.root, "workbuddy", apply=True, replace=True)
        self.assertEqual(target.read_bytes(), b"new local edit")

    def test_invalid_root_and_replace_without_apply(self):
        with self.assertRaises(ValueError):
            sk.install(self.root / "missing", "codex")
        with self.assertRaises(ValueError):
            sk.install(self.root, "codex", replace=True)


if __name__ == "__main__":
    unittest.main()
