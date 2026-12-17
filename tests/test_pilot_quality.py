"""Regressions discovered by the real NovelKit pilot, without paid API calls."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import creative, pipeline, prompts
from novelkit.config import load_config
from novelkit.db import DB
from novelkit.textutil import word_count
from test_creative_v2 import BODY, Model


class LongerModel(Model):
    def text(self, system, user, *, task="", stream=False):
        if task == "creative_repair":
            self.tasks.append(task)
            self.body += "他绕过石阶，将门闩交还守卫。"
            return self.body
        return super().text(system, user, task=task, stream=stream)


class PilotQualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("length", "篇幅测试")
        self.project = dict(self.db.project("length"))
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,'来客','planned',?)", (self.pid, '{"goal":"查明来意"}'))
        self.db.commit()
        self.cfg = load_config(Path(self.tmp.name) / "missing-config.json")
        self.cfg["writing"].update(creative_v2=True, creative_min_words=word_count(BODY)+1, creative_max_repairs=0, save_chapter_files=False)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def run_model(self, model):
        with patch("novelkit.creative.scorer.score_chapter", return_value={"score": 100, "passed": True, "vetoes": []}), patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            return pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 1, stream=False)

    def test_length_gate_rejects_even_high_static_score(self):
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(Model())
        self.assertFalse(self.db.val("SELECT text FROM chapter WHERE project_id=?", (self.pid,)))

    def test_length_repair_requires_fresh_double_review(self):
        self.cfg["writing"]["creative_max_repairs"] = 1
        model = LongerModel()
        self.run_model(model)
        self.assertEqual(model.tasks.count("creative_repair"), 1)
        self.assertEqual(model.tasks.count("review_editor"), 2)
        self.assertEqual(model.tasks.count("review_reader"), 2)
        self.assertGreaterEqual(word_count(self.db.val("SELECT text FROM chapter WHERE project_id=?", (self.pid,))), self.cfg["writing"]["creative_min_words"])

    def test_invalid_minimum_rejected(self):
        self.assertEqual(creative.minimum_words({}), 0)
        for value in (True, -1, 50001, "3000"):
            with self.assertRaises(creative.CreativeError):
                creative.minimum_words({"creative_min_words": value})

    def test_prompt_explicit_minimum_and_neutral_genre(self):
        prompt = prompts.writer_user({"words": 2800, "min_words": 3000})
        self.assertIn("正文至少 3000 字", prompt)
        self.assertNotIn("±15%", prompt)
        self.assertNotIn("上古法门", prompts.WRITER_SYS)
        self.assertNotIn("器物与符箓说", prompts.WRITER_SYS)
        self.assertIn("±15%", prompts.writer_user({"words": 3200}))


if __name__ == "__main__":
    unittest.main()
