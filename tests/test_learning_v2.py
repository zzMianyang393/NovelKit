"""Version-bound expectation transitions and observational learning reports."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import craft_memory, expectations, learning, pipeline, story_state
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from test_creative_v2 import Model, BODY, FIXED


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("learning", "学习实验", genre="玄幻")
        self.other = self.db.create_project("other", "另一本")
        self.project = dict(self.db.project("learning"))
        self.cfg = load_config()
        self.cfg["writing"].update(creative_v2=True, expectation_ledger_v2=True, arc_review_every=2, save_chapter_files=False)
        for no in range(1, 5):
            self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline,text) VALUES(?,?,?,'planned',?,?)", (self.pid, no, f"来客{no}", '{"goal":"查明名称"}', BODY))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def model(self, status="open", evidence="陆沉收起账本。", wrong_basis=False, key=None):
        model = Mock()
        def respond(system, user, **kw):
            data = json.loads(user)
            end = max(map(int, data["versions"]))
            update = dict(id=key or (f"E{end}-1" if status == "open" else "E2-1"), promise="揭示来客身份", status=status, target=4, chapter=end, evidence=evidence)
            if status == "open" and end == 4:
                update["target"] = 6
            return dict(versions=data["versions"], summary="已有进展", expectation="来客身份", issues=[], expectation_basis="wrong" if wrong_basis else data["expectation_basis"], expectation_updates=[update])
        model.json.side_effect = respond
        return model

    def arc(self, end, model, candidate=None):
        return story_state.arc_review(self.db, self.pid, self.project, self.cfg, model, end, candidate)

    def test_expectation_open_progress_fulfill_and_no_future_leak(self):
        self.arc(2, self.model())
        self.assertFalse(expectations.ledger(self.db, self.pid, 2))
        self.assertEqual(expectations.ledger(self.db, self.pid, 3)["E2-1"]["status"], "open")
        self.assertIn("揭示来客身份", expectations.render(self.db, self.pid, 3))
        self.assertFalse(expectations.ledger(self.db, self.other, 3))
        self.arc(4, self.model("fulfilled"))
        self.assertEqual(expectations.ledger(self.db, self.pid, 5)["E2-1"]["status"], "fulfilled")
        self.assertEqual(expectations.render(self.db, self.pid, 5), "")

    def test_expectation_evidence_and_basis_and_unknown_id_rejected(self):
        self.arc(2, self.model())
        for model in (self.model("fulfilled", evidence="编造的证据"), self.model("fulfilled", wrong_basis=True), self.model("fulfilled", key="E99-1")):
            with self.assertRaises(ValueError):
                self.arc(4, model)
        self.assertEqual(expectations.ledger(self.db, self.pid, 5)["E2-1"]["status"], "open")

    def test_stale_window_invalidates_dependent_transitions(self):
        self.arc(2, self.model())
        self.arc(4, self.model("progressed"))
        self.assertEqual(expectations.ledger(self.db, self.pid, 5)["E2-1"]["status"], "progressed")
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (FIXED, self.pid))
        self.db.commit()
        self.assertFalse(expectations.ledger(self.db, self.pid, 5))
        model = self.model()
        self.arc(4, model)
        self.assertEqual(model.json.call_count, 1)
        self.assertIn("E4-1", expectations.ledger(self.db, self.pid, 5))

    def test_candidate_expectations_not_visible_until_save(self):
        self.arc(2, self.model(), ("新标题", FIXED))
        self.assertFalse(expectations.ledger(self.db, self.pid, 3))
        self.db.ex("UPDATE chapter SET title=?,text=? WHERE project_id=? AND no=2", ("新标题", FIXED, self.pid))
        self.db.commit()
        self.assertIn("E2-1", expectations.ledger(self.db, self.pid, 3))

    def test_expectations_reach_actual_writer(self):
        self.arc(2, self.model())
        self.db.ex("UPDATE chapter SET text='' WHERE project_id=? AND no=3", (self.pid,))
        self.db.commit()
        model = Model()
        original = model.json
        def respond(system, user, *, task=""):
            result = original(system, user, task=task)
            if task in ("review_editor", "review_reader"):
                result["chapter_no"] = 3
            return result
        with patch.object(model, "json", side_effect=respond), patch.object(model, "text", wraps=model.text) as write, patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 3, stream=False)
        self.assertIn("揭示来客身份", write.call_args_list[0].args[1])

    def case(self):
        cid = craft_memory.add(self.db, self.pid, "lesson", dict(situation="名称错误", weak="称谓错", preferred="核对姓名", reason="一致性", tags=["名称"]), "test")
        craft_memory.decide(self.db, self.pid, cid, "approved")
        return cid

    def test_observational_report_and_human_rating_version_bound(self):
        cid = self.case()
        self.db.ex("UPDATE chapter SET text='' WHERE project_id=? AND no=1", (self.pid,))
        self.db.commit()
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, Model(typo=True), 1, stream=False)
        case = next(c for c in learning.summarize(self.db, self.pid)["cases"] if c["id"] == cid)
        self.assertEqual(case["referenced_runs"], 1)
        self.assertEqual(case["current_initial_tag_matches"], 1)
        self.assertEqual(case["current_final_tag_matches"], 0)
        rid = case["current_run_ids"][0]
        learning.rate(self.db, self.pid, cid, rid, "helpful", "确有帮助")
        learning.rate(self.db, self.pid, cid, rid, "neutral", "重新评价")
        self.assertEqual(learning.summarize(self.db, self.pid)["cases"][0]["human_feedback"], {"helpful": 0, "neutral": 1, "harmful": 0})
        with self.assertRaises(ValueError):
            learning.rate(self.db, self.other, cid, rid, "helpful", "跨书")
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (BODY, self.pid))
        self.db.commit()
        self.assertEqual(learning.summarize(self.db, self.pid)["cases"][0]["current_accepted_runs"], 0)
        with self.assertRaises(ValueError):
            learning.rate(self.db, self.pid, cid, rid, "helpful", "旧稿")

    def test_repeated_diagnosis_uses_prior_evidence(self):
        old = [dict(kind="名称", message="错名", fix="核对", evidence="姜离")]
        new = [dict(kind="名称", message="仍错", fix="查人物档案", evidence="姜离")]
        self.assertEqual(learning.repeat_diagnosis(old, new)[0]["prior_attempts"][0]["fix"], "核对")
        self.assertEqual(learning.repeat_diagnosis(old, [dict(kind="剧情")]), [])

    def test_repeat_failure_escalates_repair_scope(self):
        self.cfg["writing"].update(failure_reflection_v2=True, creative_max_repairs=2)
        self.db.ex("UPDATE chapter SET text='' WHERE project_id=? AND no=1", (self.pid,))
        self.db.commit()
        model = Model(typo=True, never_fix=True)
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}), patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
            with self.assertRaises(pipeline.PipelineError):
                pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 1, stream=False)
        self.assertIn("creative_repair", model.tasks)
        self.assertTrue(self.db.val("SELECT COUNT(*) FROM run_log WHERE detail LIKE '%repeat_diagnosis%'"))
        self.assertFalse(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,)))


if __name__ == "__main__":
    unittest.main()
