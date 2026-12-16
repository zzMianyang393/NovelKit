"""Offline acceptance tests for approved craft memory."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import craft_memory as cm, pipeline
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from test_creative_v2 import Model, PLAN, BODY, FIXED

CASE = dict(situation="山门来客试探", weak="重复解释身份", preferred="用选择表现怀疑", reason="让读者自行推断", tags=["来客", "试探"], evidence="参考片段原句")
PROFILE = {k: "克制表达" for k in cm.PROFILE_FIELDS}


class CraftMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("a", "甲书", genre="玄幻")
        self.other = self.db.create_project("b", "乙书")
        self.project = dict(self.db.project("a"))
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,?,'planned',?)", (self.pid, "山门来客", '{"goal":"查明来客身份"}'))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add(self, kind="case", data=CASE, **kw):
        return cm.add(self.db, self.pid, kind, data, "test", **kw)

    def approve(self, cid):
        cm.decide(self.db, self.pid, cid, "approved")

    def test_pending_rejected_and_cross_project_isolated(self):
        cid = self.add()
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, "来客"), [])
        self.approve(cid)
        self.assertEqual(cm.retrieve(self.db, self.other, 1, "来客"), [])
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, "来客")[0]["id"], cid)
        cm.decide(self.db, self.pid, cid, "rejected")
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, "来客"), [])

    def test_relevance_budget_and_no_raw_sample(self):
        cid = self.add()
        self.approve(cid)
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, "炼丹"), [])
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, "来客", budget=10), [])
        self.assertNotIn("参考片段原句", cm.render(cm.retrieve(self.db, self.pid, 1, "来客")))
        self.assertEqual(self.add(), cid)

    def test_only_one_approved_profile(self):
        first = self.add("profile", PROFILE)
        second = self.add("profile", dict(PROFILE, voice="诙谐"))
        self.approve(first)
        self.approve(second)
        result = cm.retrieve(self.db, self.pid, 1, "不相关")
        self.assertEqual([r["id"] for r in result], [second])
        self.assertEqual(cm.list_cases(self.db, self.pid)[0]["status"], "retired")

    def test_semantic_analysis_checks_quotes(self):
        sample = "山门来客递给她一张纸。" * 20
        llm = Mock()
        llm.json.return_value = dict(profile=PROFILE, cases=[dict(CASE, evidence="不存在的引文")])
        with self.assertRaises(ValueError):
            cm.analyze(llm, sample)
        llm.json.return_value = dict(profile=PROFILE, cases=[dict(CASE, evidence="山门来客递给她一张纸。")])
        profile, cases = cm.analyze(llm, sample)
        self.assertEqual(profile, PROFILE)
        self.assertEqual(cases[0]["evidence"], "山门来客递给她一张纸。")

    def test_feedback_needs_committed_matching_version(self):
        cid = self.add("lesson", CASE, chapter_no=1, version_hash=text_digest(BODY))
        with self.assertRaises(ValueError):
            self.approve(cid)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (BODY, self.pid))
        self.db.commit()
        self.approve(cid)
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, "来客"), [])
        self.assertEqual(cm.retrieve(self.db, self.pid, 2, "来客")[0]["id"], cid)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (FIXED, self.pid))
        self.db.commit()
        self.assertEqual(cm.retrieve(self.db, self.pid, 2, "来客"), [])

    def test_integration_approved_case_reaches_plan_and_writer(self):
        cid = self.add()
        self.approve(cid)
        cfg = load_config()
        cfg["writing"].update(creative_v2=True, save_chapter_files=False)
        model = Model()
        with patch.object(model, "json", wraps=model.json) as call, patch.object(model, "text", wraps=model.text) as write, \
             patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), \
             patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            pipeline.run_chapter(self.db, self.pid, self.project, cfg, model, 1, stream=False)
        self.assertIn(CASE["preferred"], call.call_args_list[0].args[1])
        self.assertIn(CASE["preferred"], write.call_args_list[0].args[1])

    def test_repaired_chapter_proposes_pending_lesson(self):
        cfg = load_config()
        cfg["writing"].update(creative_v2=True, save_chapter_files=False)
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), \
             patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            pipeline.run_chapter(self.db, self.pid, self.project, cfg, Model(typo=True), 1, stream=False)
        lessons = cm.list_cases(self.db, self.pid)
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0]["status"], "pending")
        self.approve(lessons[0]["id"])
        self.assertEqual(cm.retrieve(self.db, self.pid, 2, "名称错误")[0]["kind"], "lesson")

    def test_bad_sample_and_profile_rejected(self):
        with self.assertRaises(ValueError):
            cm.analyze(Mock(), "太短")
        with self.assertRaises(ValueError):
            self.add("profile", {})
        with self.assertRaises(ValueError):
            self.add(data=dict(CASE, tags="来客"))


if __name__ == "__main__":
    unittest.main()
