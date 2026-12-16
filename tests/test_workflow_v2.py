"""Checkpoint recovery, bounded re-planning and canonical-history protection."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import pipeline, workflow
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from novelkit.llm import LLMError
from test_creative_v2 import Model, BODY, FIXED, PLAN


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("workflow", "工作流实验", genre="玄幻")
        self.project = dict(self.db.project("workflow"))
        self.cfg = load_config()
        self.cfg["writing"].update(creative_v2=True, checkpoint_v2=True, creative_max_repairs=1, save_chapter_files=False)
        self.add_chapter(1)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add_chapter(self, no, body="", goal="查明来意"):
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline,text) VALUES(?,?,?,'planned',?,?)",
                   (self.pid, no, f"山门来客{no}", json.dumps({"goal": goal, "characters": ["陆沉"]}, ensure_ascii=False), body))
        self.db.commit()

    def run_model(self, model, **kwargs):
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), \
             patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            return pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 1, stream=False, **kwargs)

    def state(self):
        return json.loads(self.db.val("SELECT payload FROM creative_checkpoint WHERE project_id=? AND chapter_no=1", (self.pid,)))

    def text(self):
        return self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,), "")

    def test_resume_after_writer_failure(self):
        model = Model()
        with patch.object(model, "text", side_effect=LLMError("服务中断")):
            with self.assertRaises(pipeline.PipelineError):
                self.run_model(model)
        self.assertEqual(self.state()["stage"], "planned")
        self.assertFalse(self.text())
        model.tasks.clear()
        self.run_model(model)
        self.assertEqual(model.tasks, ["write", "review_editor", "review_reader"])
        self.assertEqual(self.text(), BODY)
        self.assertFalse(self.db.val("SELECT COUNT(*) FROM creative_checkpoint"))

    def test_resume_draft_after_review_interruption(self):
        model = Model()
        original = model.json
        def interrupt(system, user, *, task=""):
            if task == "review_reader":
                raise LLMError("审稿服务不可用")
            return original(system, user, task=task)
        with patch.object(model, "json", side_effect=interrupt):
            with self.assertRaises(pipeline.PipelineError):
                self.run_model(model)
        self.assertEqual(self.state()["stage"], "draft")
        model.tasks.clear()
        self.run_model(model)
        self.assertEqual(model.tasks, ["review_editor", "review_reader"])

    def test_resume_assessment_after_repair_interruption(self):
        model = Model(typo=True)
        original = model.json
        def interrupt(system, user, *, task=""):
            if task == "creative_patch":
                raise LLMError("修复服务不可用")
            return original(system, user, task=task)
        with patch.object(model, "json", side_effect=interrupt):
            with self.assertRaises(pipeline.PipelineError):
                self.run_model(model)
        self.assertEqual(self.state()["stage"], "assessed")
        model.tasks.clear()
        self.run_model(model)
        self.assertEqual(model.tasks, ["creative_patch", "review_editor", "review_reader"])
        self.assertEqual(self.text(), FIXED)

    def test_outline_change_invalidates_checkpoint(self):
        model = Model()
        with patch.object(model, "text", side_effect=LLMError("中断")):
            with self.assertRaises(pipeline.PipelineError):
                self.run_model(model)
        self.db.ex("UPDATE chapter SET outline=? WHERE project_id=? AND no=1", ('{"goal":"拒绝来客"}', self.pid))
        self.db.commit()
        model.tasks.clear()
        self.run_model(model)
        self.assertEqual(model.tasks[0], "creative_plan")

    def test_terminal_rejection_is_not_resumed_as_pass(self):
        self.cfg["writing"]["creative_max_repairs"] = 0
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model(bad_reader=True))
        self.assertEqual(self.state()["stage"], "closed")
        self.assertFalse(self.text())
        good = Model()
        self.run_model(good)
        self.assertEqual(good.tasks[0], "creative_plan")

    def test_accepted_checkpoint_retries_save_without_model_calls(self):
        model = Model()
        with patch("novelkit.pipeline.save_chapter_text", side_effect=RuntimeError("存储故障")):
            with self.assertRaisesRegex(RuntimeError, "存储故障"):
                self.run_model(model)
        self.assertEqual(self.state()["stage"], "accepted")
        model.tasks.clear()
        self.run_model(model)
        self.assertEqual(model.tasks, [])
        self.assertEqual(self.text(), BODY)

    def test_structural_rejection_replans_instead_of_polishing(self):
        self.cfg["writing"]["creative_replan_v2"] = True
        model = Model(bad_reader=True)
        original = model.json
        def responses(system, user, *, task=""):
            if task == "creative_plan" and "失败方案与证据" in user:
                model.tasks.append(task)
                model.bad_reader = False
                model.body = FIXED
                return dict(PLAN, selected_id="B")
            return original(system, user, task=task)
        with patch.object(model, "json", side_effect=responses):
            self.run_model(model)
        self.assertEqual(model.tasks.count("creative_plan"), 2)
        self.assertEqual(model.tasks.count("write"), 2)
        self.assertEqual(model.tasks.count("review_reader"), 2)
        self.assertEqual(self.text(), FIXED)

    def arc(self):
        row = self.db.one("SELECT title,text FROM chapter WHERE project_id=? AND no=1", (self.pid,))
        return dict(versions={"1": text_digest(row["title"] + "\n" + row["text"])}, summary="已经交涉", expectation="来客身份", issues=[])

    def adaptation_model(self, *, no=None, mutate=False):
        model = Mock()
        def response(system, user, **kw):
            data = json.loads(user)
            item = data["plans"][0]
            if mutate:
                self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=?", (BODY, self.pid, item["no"]))
                self.db.commit()
            return dict(key=data["key"], reason="回应读者期待", changes=[dict(no=no if no is not None else item["no"], base_hash=item["base_hash"], goal="兑现线索", conflict="利益冲突", turn="暴露来意", hook="新选择")])
        model.json.side_effect = response
        return model

    def test_adapt_unwritten_only_and_preserve_manual_edits(self):
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (BODY, self.pid))
        self.db.commit()
        self.add_chapter(2)
        self.add_chapter(3, BODY)
        model = self.adaptation_model()
        self.assertTrue(workflow.adapt(self.db, self.pid, self.project, self.cfg, model, 2, self.arc()))
        outline = json.loads(self.db.val("SELECT outline FROM chapter WHERE project_id=? AND no=2", (self.pid,)))
        self.assertEqual(outline["goal"], "兑现线索")
        self.assertEqual(outline["characters"], ["陆沉"])
        self.assertEqual(json.loads(self.db.val("SELECT outline FROM chapter WHERE project_id=? AND no=3", (self.pid,)))["goal"], "查明来意")
        self.db.ex("UPDATE chapter SET outline=? WHERE project_id=? AND no=2", ('{"goal":"人工调整"}', self.pid))
        self.db.commit()
        self.assertFalse(workflow.adapt(self.db, self.pid, self.project, self.cfg, model, 2, self.arc()))
        self.assertEqual(model.json.call_count, 1)
        self.assertIn("人工调整", self.db.val("SELECT outline FROM chapter WHERE project_id=? AND no=2", (self.pid,)))

    def test_adapt_rejects_past_and_concurrent_changes(self):
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (BODY, self.pid))
        self.db.commit()
        self.add_chapter(2)
        for model in (self.adaptation_model(no=1), self.adaptation_model(mutate=True)):
            with self.assertRaises(ValueError):
                workflow.adapt(self.db, self.pid, self.project, self.cfg, model, 2, self.arc())
        self.assertIn("查明来意", self.db.val("SELECT outline FROM chapter WHERE project_id=? AND no=2", (self.pid,)))
        self.assertFalse(self.db.val("SELECT COUNT(*) FROM run_log WHERE action='outline_adapt_v2'"))

    def test_current_arc_candidate_is_replanned_and_reaudited(self):
        self.cfg["writing"].update(arc_review_v2=True, creative_replan_v2=True)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (BODY, self.pid))
        self.db.commit()
        for no in range(2, 6):
            self.add_chapter(no, BODY if no < 5 else "")
        model = Model()
        original = model.json
        calls = []
        def responses(system, user, *, task=""):
            if task == "arc_review":
                payload = json.loads(user)
                calls.append(payload["versions"])
                issues = [] if len(calls) > 1 else [dict(severity="high", kind="重复", message="冲突停滞", fix="改变后果", chapter=5, evidence="陆沉收起账本。")]
                return dict(versions=payload["versions"], summary="发生交涉", expectation="身份", issues=issues)
            if task == "creative_plan" and "失败方案与证据" in user:
                model.body = FIXED
                return dict(PLAN, selected_id="B")
            return original(system, user, task=task)
        with patch.object(model, "json", side_effect=responses), \
             patch("novelkit.creative.assess", return_value={"issues": [], "blockers": []}), \
             patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 5, stream=False)
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[0]["5"], calls[1]["5"])
        self.assertEqual(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=5", (self.pid,)), FIXED)
        self.assertEqual(self.text(), BODY)

    def test_adaptation_reaches_real_pipeline_before_context_build(self):
        self.cfg["writing"].update(arc_review_v2=True, dynamic_outline_v2=True, arc_review_every=2)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (BODY, self.pid))
        self.db.commit()
        self.add_chapter(2, BODY)
        self.add_chapter(3)
        model = self.adaptation_model()
        original = model.json.side_effect
        def responses(system, user, **kw):
            if kw.get("task") == "arc_review":
                return dict(versions=json.loads(user)["versions"], summary="已有交涉", expectation="身份", issues=[])
            return original(system, user, **kw)
        model.json.side_effect = responses
        def compose(db, pid, project, cfg, llm, no, title, ctx, *args, **kw):
            self.assertEqual(ctx["outline"]["goal"], "兑现线索")
            return FIXED, []
        with patch("novelkit.creative.compose", side_effect=compose), patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 3, stream=False)
        self.assertEqual(self.text(), BODY)

    def test_concurrent_body_change_is_not_overwritten(self):
        model = Model()
        def compose(*args, **kwargs):
            self.db.ex("UPDATE chapter SET text='用户的新正文' WHERE project_id=? AND no=1", (self.pid,))
            self.db.commit()
            return BODY, []
        with patch("novelkit.creative.compose", side_effect=compose):
            with self.assertRaisesRegex(pipeline.PipelineError, "拒绝覆盖"):
                self.run_model(model)
        self.assertEqual(self.text(), "用户的新正文")


if __name__ == "__main__":
    unittest.main()
