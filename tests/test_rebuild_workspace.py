"""Rebuild from explicit seed without mutating existing canon or copying old memory."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import rebuild_workspace as rw
from novelkit.config import load_config
from novelkit.db import DB
from novelkit.llm import LLMError, MockLLM
from test_batch1_pipeline_reliability import GOOD_TEXT_V1, GOOD_TEXT_V2, _sample_extract


class RebuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.db"
        self.out = self.root / "workspace"
        self.db = DB(self.source)
        self.pid = self.db.create_project("demo", "测试作品", genre="仙侠")
        self.db.ex("INSERT INTO character(project_id,name) VALUES(?,?)", (self.pid, "旧污染人物"))
        self.db.ex("INSERT INTO volume(project_id,no,title) VALUES(?,1,'第一卷')", (self.pid,))
        for no in (1, 2, 3):
            self.db.ex("INSERT INTO chapter(project_id,no,title,text,status,outline) VALUES(?,?,?,?,?,?)", (self.pid, no, f"原题{no}", GOOD_TEXT_V1 if no<3 else "", "final" if no<3 else "planned", '{"goal":"目标"}'))
        self.db.commit()
        self.cfg = load_config()
        self.seed = {"characters": [{"name": "陆沉", "role": "观主"}]}

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def prepare(self, **kw):
        return rw.prepare(self.source, "demo", self.seed, self.out, **kw)

    def candidate(self):
        return DB(self.out / "candidate.db", readonly=True)

    def model(self, fail_at=None):
        model = Mock()
        def extract(llm, db, pid, project, no, outline, body):
            self.assertFalse(db.val("SELECT COUNT(*) FROM character WHERE name='旧污染人物'"))
            self.assertFalse(db.val("SELECT COUNT(*) FROM chapter WHERE no>=? AND text<>''", (no,)))
            if no == fail_at:
                raise LLMError("中断")
            return _sample_extract(no, title="模型错误标题", fs_action="plant" if no==1 else "touch")
        return model, extract

    def test_preparation_isolated_and_future_bodies_absent(self):
        self.prepare()
        db = self.candidate()
        try:
            self.assertEqual(db.val("SELECT COUNT(*) FROM chapter WHERE text<>''"), 0)
            self.assertEqual(db.val("SELECT name FROM character"), "陆沉")
            self.assertEqual(db.val("SELECT title FROM volume"), "第一卷")
        finally:
            db.close()
        self.assertEqual(self.db.val("SELECT name FROM character"), "旧污染人物")
        with self.assertRaises(FileExistsError):
            self.prepare()

    def test_rebuild_resume_and_title_preservation(self):
        self.prepare()
        model, extract = self.model()
        with patch("novelkit.rebuild_workspace.agents.extract", side_effect=extract) as call:
            self.assertEqual(rw.advance(self.out, model, self.cfg, 1)["status"], "partial")
            result = rw.advance(self.out, model, self.cfg, 1)
            self.assertEqual(result["status"], "legacy_memory_rebuilt")
            self.assertFalse(result["canonical_write_allowed"])
            rw.advance(self.out, model, self.cfg)
            self.assertEqual(call.call_count, 2)
        db = self.candidate()
        try:
            self.assertEqual(db.val("SELECT title FROM chapter WHERE no=1"), "原题1")
            self.assertEqual(db.val("SELECT status FROM chapter WHERE no=1"), "final")
            self.assertEqual(db.val("SELECT COUNT(*) FROM chapter WHERE extract_status='done'"), 2)
            self.assertEqual(db.val("SELECT COUNT(*) FROM timeline_event"), 2)
            self.assertEqual(db.val("SELECT COUNT(*) FROM chapter WHERE text<>''"), 2)
        finally:
            db.close()
        self.assertEqual(self.db.val("SELECT COUNT(*) FROM timeline_event"), 0)

    def test_failed_extraction_never_commits_body(self):
        self.prepare()
        model, extract = self.model(fail_at=2)
        with patch("novelkit.rebuild_workspace.agents.extract", side_effect=extract):
            with self.assertRaises(LLMError):
                rw.advance(self.out, model, self.cfg)
        db = self.candidate()
        try:
            self.assertEqual(db.val("SELECT COUNT(*) FROM chapter WHERE extract_status='done'"), 1)
            self.assertFalse(db.val("SELECT text FROM chapter WHERE no=2"))
        finally:
            db.close()
        model, extract = self.model()
        with patch("novelkit.rebuild_workspace.agents.extract", side_effect=extract) as call:
            self.assertEqual(rw.advance(self.out, model, self.cfg)["completed"], 2)
            self.assertEqual(call.call_count, 1)

    def test_source_change_rejects_resume(self):
        self.prepare()
        self.db.ex("UPDATE chapter SET text=? WHERE no=2", (GOOD_TEXT_V2,))
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "原作品版本"):
            rw.advance(self.out, Mock(), self.cfg)

    def test_candidate_version_and_review_binding(self):
        original = rw.source_snapshot(self.source, "demo")
        packet = {"basis": rw.revision_basis(original), "project": "demo", "start": 1, "end": 1, "bodies": {"1": GOOD_TEXT_V2}}
        report = {"packet_hash": rw.digest(packet), "status": "scope_passed", "canonical_write_allowed": False, "reviewed": [1, 2]}
        with self.assertRaises(ValueError):
            self.prepare(packet=packet, report=dict(report, packet_hash="old"))
        self.prepare(packet=packet, report=report)
        model, extract = self.model()
        with patch("novelkit.rebuild_workspace.agents.extract", side_effect=extract):
            rw.advance(self.out, model, self.cfg)
        db = self.candidate()
        try:
            self.assertEqual(db.val("SELECT text FROM chapter WHERE no=1"), GOOD_TEXT_V2)
        finally:
            db.close()
        self.assertEqual(self.db.val("SELECT text FROM chapter WHERE no=1"), GOOD_TEXT_V1)

    def test_invalid_seed_or_mock_rejected(self):
        with self.assertRaises(ValueError):
            rw.prepare(self.source, "demo", {}, self.out)
        with self.assertRaises(ValueError):
            rw.prepare(self.source, "demo", {"events": [{"chapter_no": 2}]}, self.out)
        self.prepare()
        with self.assertRaises(ValueError):
            rw.advance(self.out, MockLLM(), self.cfg)

    def test_manifest_and_database_must_match(self):
        self.prepare()
        path = self.out / "input.json"
        import json
        payload = json.loads(path.read_text())
        payload["chapters"][0]["text"] = GOOD_TEXT_V2
        path.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "清单"):
            rw.advance(self.out, Mock(), self.cfg)


if __name__ == "__main__":
    unittest.main()
