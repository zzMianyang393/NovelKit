"""V2 tests use deterministic model doubles, not claims about literary quality."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import creative, pipeline, review
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from novelkit.llm import BaseLLM

BODY = "陆沉收起账本。他让姜璃去后山查访来客，自己留在山门，等待对方先露出破绽。" * 10 + "他叫住姜离，递给她一张旧纸。"
FIXED = BODY.replace("姜离", "姜璃")
PLAN = dict(candidates=[dict(id="A", development="试探", consequence="暴露线索", tradeoff="消耗时间"),
                        dict(id="B", development="直接质问", consequence="冲突升级", tradeoff="失去隐蔽")],
            selected_id="A", rationale="先观察可保留筹码", reader_expectation="来客身份", author_intent="省略无关陈设",
            character_choices=[dict(character="陆沉", knows="有人来访", goal="确认来意", choice="查访", cost="等待")],
            scenes=[dict(pov="陆沉", goal="查来意", choice="分头行动", consequence="发现线索", omit="房间陈设")])


class Model(BaseLLM):
    def __init__(self, *, invalid_plan=False, stale=False, fabricated=False, bad_reader=False, typo=False, never_fix=False, patch_unrelated=False):
        self.tasks = []
        self.invalid_plan, self.stale, self.fabricated = invalid_plan, stale, fabricated
        self.bad_reader, self.typo, self.never_fix, self.patch_unrelated = bad_reader, typo, never_fix, patch_unrelated
        self.body = BODY

    def text(self, system, user, *, task="", stream=False):
        self.tasks.append(task)
        if task == "write":
            assert "创作决策" in user and "先观察可保留筹码" in user
            return self.body
        if task == "creative_repair":
            self.body = FIXED
            return self.body
        raise AssertionError(task)

    def json(self, system, user, *, task=""):
        self.tasks.append(task)
        if task == "creative_plan":
            return dict(PLAN, selected_id="missing") if self.invalid_plan else PLAN
        if task == "creative_patch":
            self.body = FIXED
            if self.patch_unrelated:
                return {"edits": [{"before": "一张旧纸", "after": "一把长剑"}]}
            return {"edits": [{"before": "姜离", "after": "姜璃"}]}
        if task not in ("review_editor", "review_reader"):
            raise AssertionError(task)
        mode = task.split("_")[1]
        data = dict(chapter_no=1, text_hash="old" if self.stale else text_digest(self.body), issues=[])
        rating = dict(score=8, evidence="陆沉收起账本。", reason="人物主动查访")
        if mode == "editor":
            data.update(four_questions={k: dict(answer="有具体行动", evidence="陆沉收起账本。") for k in review.QUESTIONS},
                        style=rating, ai_tone=rating, character_choices=[], repetition=[], continuity_issues=[], item_events=[])
            if self.fabricated:
                data["issues"] = [dict(severity="high", kind="逻辑", message="矛盾", evidence="不存在的句子", fix="修改")]
            if self.typo and (self.body == BODY or self.never_fix):
                data["issues"] = [dict(severity="high", kind="名称", message="名称有误", evidence="姜离" if self.body == BODY else "姜璃", fix="核对名字")]
        else:
            score = dict(rating, score=3, reason="没有足够冲突") if self.bad_reader else rating
            data.update(reader_questions={k: dict(answer="有明确选择", evidence="陆沉收起账本。") for k in review.READER_QUESTIONS},
                        willingness_to_continue=score, ai_tone=rating)
        return data


class V2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("v2-test", "剧情实验", genre="玄幻")
        self.project = dict(self.db.project("v2-test"))
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,?,'planned',?)",
                   (self.pid, "山门来客", '{"goal":"查明来意"}'))
        self.db.commit()
        self.cfg = load_config()
        self.cfg["writing"].update(creative_v2=True, creative_max_repairs=1, auto_revise=True, save_chapter_files=False)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def run_model(self, model, *, vetoes=None):
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": False, "score": 20, "vetoes": vetoes or []}), \
             patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            return pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 1, stream=False)

    def stages(self):
        return [json.loads(r["detail"]) for r in self.db.q("SELECT detail FROM run_log WHERE action='creative_v2' ORDER BY id")]

    def text(self):
        return self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,), "")

    def test_planning_reviews_and_commit(self):
        m = Model()
        self.run_model(m)
        self.assertEqual(m.tasks, ["creative_plan", "write", "review_editor", "review_reader"])
        self.assertEqual(self.text(), BODY)
        self.assertEqual([s["stage"] for s in self.stages()], ["planned", "draft", "assessed", "accepted"])

    def test_invalid_plan_stops_before_writing(self):
        m = Model(invalid_plan=True)
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(m)
        self.assertNotIn("write", m.tasks)
        self.assertFalse(self.text())

    def test_stale_review_stops_commit(self):
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model(stale=True))
        self.assertFalse(self.text())
        self.assertEqual(self.stages()[-1]["stage"], "failed")

    def test_fabricated_evidence_stops_commit(self):
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model(fabricated=True))
        self.assertFalse(self.text())

    def test_reader_rejection_retries_then_blocks(self):
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model(bad_reader=True))
        self.assertFalse(self.text())
        self.assertEqual(sum(s["stage"] == "assessed" for s in self.stages()), 2)

    def test_local_repair_preserves_rest_and_is_reviewed(self):
        m = Model(typo=True)
        self.run_model(m)
        self.assertEqual(self.text(), FIXED)
        self.assertEqual(m.tasks.count("review_editor"), 2)
        self.assertEqual(m.tasks.count("review_reader"), 2)
        self.assertIn("creative_patch", m.tasks)
        self.assertEqual(next(s["scope"] for s in self.stages() if s["stage"] == "repaired"), "local")

    def test_unrelated_local_patch_is_rejected(self):
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model(typo=True, patch_unrelated=True))
        self.assertFalse(self.text())

    def test_persistent_problem_not_saved(self):
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model(typo=True, never_fix=True))
        self.assertFalse(self.text())

    def test_hard_veto_still_blocks(self):
        self.cfg["writing"]["creative_max_repairs"] = 0
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model(), vetoes=[{"message": "字数不足", "fix": "增加有效剧情"}])
        self.assertFalse(self.text())

    def test_duplicate_or_overlapping_patch_rejected(self):
        with self.assertRaises(creative.CreativeError):
            creative.apply_edits("甲乙甲", {"edits": [{"before": "甲", "after": "丙"}]})
        with self.assertRaises(creative.CreativeError):
            creative.apply_edits("甲乙丙", {"edits": [{"before": "甲乙", "after": "丁"}, {"before": "乙丙", "after": "戊"}]})


if __name__ == "__main__":
    unittest.main()
