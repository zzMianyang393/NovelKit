"""Creative effort selection, budget allocation and arbitration regression tests."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import creative_policy as cp, pipeline, scene_engine as se
from novelkit.config import load_config
from novelkit.db import DB
from novelkit.llm import LLMError
from test_creative_v2 import Model, PLAN, BODY
from test_scene_engine import SceneModel, TWO, FIRST, SECOND

CHOICES = PLAN["character_choices"] + [dict(character="姜璃", knows="来客未明", goal="保护信件", choice="先观察", cost="等待")]
DESIGN = dict(TWO, character_choices=CHOICES)

def arbitration_reply(payload):
    return dict(basis=payload["basis"], resolution="各自行动相遇，保留信息差", uncertainty="来客身份仍未知",
                actions=[dict(character=d["character"], option_id=d["selected_id"], outcome="行动受阻", cost="时间")
                         for d in payload["decisions"]])


class PolicyTests(unittest.TestCase):
    def test_manual_retains_switches(self):
        e = cp.select({"scene_write_v2": True}, {}, 8)
        self.assertEqual(e["mode"], "manual")
        self.assertTrue(e["scenes"])
        self.assertFalse(e["decisions"])
        self.assertEqual(cp.budgets({}, e), dict(craft_context_chars=2400, story_context_chars=3000, expectation_context_chars=2400))

    def test_adaptive_key_chapters(self):
        w = {"creative_effort": "adaptive"}
        for no, outline in ((1, {}), (3, {}), (5, {}), (8, {"foreshadow_payoff": ["F1"]}),
                            (8, {"importance": "climax"}), (8, {"characters": ["甲", "乙", "丙", "丁"]})):
            e = cp.select(w, outline, no)
            self.assertEqual(e["mode"], "deep")
            self.assertTrue(e["arbitration"])
        self.assertEqual(cp.select(w, {}, 8)["mode"], "standard")
        self.assertFalse(cp.select(w, {}, 8)["scenes"])

    def test_supplement_budget_caps_and_redistribution(self):
        e = cp.select({"creative_effort": "standard"}, {}, 8)
        self.assertEqual(sum(cp.budgets({}, e).values()), 4500)
        w = dict(supplement_context_chars=2000, craft_context_chars=0, story_context_chars=600, expectation_context_chars=3000)
        b = cp.budgets(w, e)
        self.assertEqual(b, dict(craft_context_chars=0, story_context_chars=600, expectation_context_chars=1400))
        self.assertEqual(sum(cp.budgets(dict(supplement_context_chars=0), e).values()), 0)

    def test_invalid_mode_or_budget_rejected(self):
        with self.assertRaises(ValueError):
            cp.select({"creative_effort": "random"}, {}, 8)
        for w in ({"supplement_context_chars": True}, {"story_context_chars": -1}, {"craft_context_chars": 8001}):
            with self.assertRaises(ValueError):
                cp.budgets(w, cp.select({}, {}, 8))


class ArbitrationTests(unittest.TestCase):
    def setUp(self):
        self.decisions = [dict(character=name, selected_id="a", options=[{"id":"a"},{"id":"b"}]) for name in ("陆沉", "姜璃")]
        self.model = Mock()
        self.model.json.side_effect = lambda system, user, **kw: arbitration_reply(json.loads(user))

    def test_valid_arbitration_and_single_character_skip(self):
        self.assertIsNone(se.arbitrate(self.model, DESIGN, self.decisions[:1]))
        self.model.json.assert_not_called()
        result = se.arbitrate(self.model, DESIGN, self.decisions)
        self.assertEqual([a["character"] for a in result["actions"]], ["陆沉", "姜璃"])
        self.assertEqual([d["selected_id"] for d in self.decisions], ["a", "a"])

    def test_stale_or_changed_action_rejected(self):
        for change in ("basis", "action", "duplicate"):
            def response(system, user, **kw):
                data = arbitration_reply(json.loads(user))
                if change == "basis":
                    data["basis"] = "old"
                elif change == "action":
                    data["actions"][0]["option_id"] = "b"
                else:
                    data["actions"][1]["character"] = data["actions"][0]["character"]
                return data
            self.model.json.side_effect = response
            with self.assertRaises(ValueError):
                se.arbitrate(self.model, DESIGN, self.decisions)


class ArbSceneModel(SceneModel):
    def json(self, system, user, *, task=""):
        if task == "creative_plan":
            self.tasks.append(task)
            return DESIGN
        if task == "character_arbitration":
            self.tasks.append(task)
            return arbitration_reply(json.loads(user))
        return super().json(system, user, task=task)


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("effort", "分级测试", genre="玄幻")
        self.project = dict(self.db.project("effort"))
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,'山门来客','planned',?)", (self.pid, '{"goal":"查访来客"}'))
        self.db.commit()
        self.cfg = load_config()
        self.cfg["writing"].update(creative_v2=True, checkpoint_v2=True, save_chapter_files=False)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def run_model(self, model):
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            return pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 1, stream=False)

    def test_standard_still_runs_both_reviews(self):
        self.cfg["writing"]["creative_effort"] = "standard"
        model = Model()
        self.run_model(model)
        self.assertEqual(model.tasks, ["creative_plan", "write", "review_editor", "review_reader"])
        self.assertEqual(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,)), BODY)

    def test_adaptive_opening_uses_arbitration_and_resume(self):
        self.cfg["writing"]["creative_effort"] = "adaptive"
        model = ArbSceneModel(interrupt=True)
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(model)
        self.assertEqual(model.tasks, ["creative_plan", "character_decision", "character_decision", "character_arbitration", "scene_write", "scene_write"])
        state = json.loads(self.db.val("SELECT payload FROM creative_checkpoint"))
        self.assertIn("arbitration", state["scene_progress"])
        self.assertEqual(state["scene_progress"]["scenes"], [FIRST])
        self.assertFalse(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,)))
        model.tasks.clear()
        model.interrupt = False
        self.run_model(model)
        self.assertEqual(model.tasks, ["scene_write", "review_editor", "review_reader"])
        self.assertEqual(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,)), se.join([FIRST, SECOND]))


if __name__ == "__main__":
    unittest.main()
