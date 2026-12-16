"""Opt-in scene composition, limited character context and style diagnostics."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import pipeline, scene_engine as se, craft_memory
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from novelkit.llm import LLMError
from test_creative_v2 import Model, PLAN, BODY, FIXED

FIRST = BODY
SECOND = "姜璃走过山门，听见来客与守卫争执。她没有立刻回报，而是先把对方留下的信件收起。" * 8 + "她在门槛停住脚步。"
REPAIRED = SECOND.replace("争执", "低声交谈").replace("她在门槛停住脚步。", "她将信纸折好。")
TWO = dict(PLAN, scenes=PLAN["scenes"] + [dict(pov="姜璃", goal="辨认信件", choice="先观察", consequence="拿到信件", omit="衣着")])


class SceneModel(Model):
    def __init__(self, interrupt=False, reject=False):
        super().__init__()
        self.interrupt, self.reject = interrupt, reject
        self.writes = 0

    def json(self, system, user, *, task=""):
        if task == "creative_plan":
            self.tasks.append(task)
            return TWO
        if task == "character_decision":
            self.tasks.append(task)
            data = json.loads(user)
            return dict(character=data["character"], selected_id="a", uncertainty="消息尚未确认", options=[dict(id=k, action=k, reason="先观察", cost="时间", belief_ids=[]) for k in ("a", "b")])
        data = super().json(system, user, task=task)
        if task == "review_editor" and self.reject and self.body.endswith(SECOND):
            data["issues"] = [dict(severity="high", kind="对白", evidence="她在门槛停住脚步。", message="语句表达问题", fix="改善表达")]
        return data

    def text(self, system, user, *, task="", stream=False):
        self.tasks.append(task)
        if task == "scene_write":
            data = json.loads(user.split("【本场任务】\n")[-1])
            self.writes += 1
            if data["index"] == 1:
                return FIRST
            if self.interrupt:
                raise LLMError("中断")
            assert data["previous_scenes"] == FIRST
            self.body = se.join([FIRST, SECOND])
            return SECOND
        if task == "scene_repair":
            self.body = se.join([FIRST, REPAIRED])
            return REPAIRED
        raise AssertionError(task)


class SceneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("scene", "场景测试", genre="玄幻")
        self.project = dict(self.db.project("scene"))
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,'山门来客','planned',?)", (self.pid, '{"goal":"查访来客"}'))
        self.db.commit()
        self.cfg = load_config()
        self.cfg["writing"].update(creative_v2=True, scene_write_v2=True, character_decision_v2=True, checkpoint_v2=True, save_chapter_files=False)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def run_model(self, model):
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            return pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 1, stream=False)

    def text(self):
        return self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,), "")

    def test_isolated_character_input_and_unknown_reference(self):
        model = Mock()
        model.json.return_value = dict(character="陆沉", selected_id="a", uncertainty="未知", options=[dict(id=k, action=k, reason="观察", cost="时间", belief_ids=["1"]) for k in ("a", "b")])
        prior = {"events": [{"description": "幕后秘密"}], "beliefs": [dict(character="陆沉", topic="来客", claim="可疑", status="suspected"), dict(character="姜璃", topic="密信", claim="秘密情报", status="confirmed")]}
        se.decide(model, PLAN["character_choices"][0], prior)
        payload = json.loads(model.json.call_args.args[1])
        self.assertEqual(payload["beliefs"][0]["status"], "suspected")
        self.assertNotIn("秘密", json.dumps(payload, ensure_ascii=False))
        model.json.return_value["options"][0]["belief_ids"] = ["2"]
        with self.assertRaises(ValueError):
            se.decide(model, PLAN["character_choices"][0], prior)

    def test_scene_generation_and_full_review(self):
        model = SceneModel()
        self.run_model(model)
        self.assertEqual(model.tasks, ["creative_plan", "character_decision", "scene_write", "scene_write", "review_editor", "review_reader"])
        self.assertEqual(self.text(), se.join([FIRST, SECOND]))

    def test_scene_checkpoint_resumes_without_regenerating_first(self):
        model = SceneModel(interrupt=True)
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(model)
        self.assertFalse(self.text())
        checkpoint = json.loads(self.db.val("SELECT payload FROM creative_checkpoint"))
        self.assertEqual(checkpoint["scene_progress"]["scenes"], [FIRST])
        model.interrupt = False
        model.tasks.clear()
        self.run_model(model)
        self.assertEqual(model.tasks, ["scene_write", "review_editor", "review_reader"])
        self.assertEqual(self.text(), se.join([FIRST, SECOND]))

    def test_scene_repair_preserves_other_scene_and_reaudits(self):
        model = SceneModel(reject=True)
        self.run_model(model)
        self.assertEqual(self.text(), se.join([FIRST, REPAIRED]))
        self.assertEqual(model.tasks.count("review_editor"), 2)
        self.assertEqual(model.tasks.count("review_reader"), 2)
        self.assertIn("scene_repair", model.tasks)

    def test_scene_target_rejects_global_ambiguous_and_stale_evidence(self):
        body = se.join([FIRST, SECOND])
        issue = dict(kind="对白", source="editor", evidence=SECOND)
        self.assertEqual(se.repair_target(body, [FIRST, SECOND], [issue]), 1)
        self.assertIsNone(se.repair_target(body, [FIRST, SECOND], [dict(issue, source="quality")]))
        self.assertIsNone(se.repair_target(body, [FIRST, SECOND], [dict(issue, evidence="姜璃")]))
        self.assertIsNone(se.repair_target(body + "新文字", [FIRST, SECOND], [issue]))

    def test_style_audit_binds_reference_and_quote(self):
        profile = {"id": 1, "kind": "profile", **{k: "克制" for k in craft_memory.PROFILE_FIELDS}}
        model = Mock()
        def respond(system, user, **kw):
            data = json.loads(user)
            return dict(text_hash=data["text_hash"], reference_hash=data["reference_hash"], status="drift", reason="文风变化", findings=[dict(dimension="voice", reason="过度解释", evidence="陆沉收起账本。")])
        model.json.side_effect = respond
        self.assertEqual(se.style_audit(model, BODY, [profile], [(1, FIXED)])["status"], "drift")
        model.json.side_effect = lambda *a, **k: dict(respond(*a, **k), text_hash="stale")
        self.assertEqual(se.style_audit(model, BODY, [profile], [])["status"], "unavailable")
        self.assertEqual(se.style_audit(model, BODY, [], [])["status"], "skipped")

    def test_style_diagnostic_is_recorded_without_overriding_gate(self):
        self.cfg["writing"]["style_drift_v2"] = True
        with patch("novelkit.creative.scene_engine.style_audit", return_value={"status": "drift", "reason": "诊断"}) as check:
            self.run_model(SceneModel())
        check.assert_called_once()
        self.assertTrue(self.text())
        self.assertTrue(self.db.val("SELECT COUNT(*) FROM run_log WHERE detail LIKE '%style_drift%'"))


if __name__ == "__main__":
    unittest.main()
