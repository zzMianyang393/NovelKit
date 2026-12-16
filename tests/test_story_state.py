"""Evidence and version gates for V2 long-form continuity."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import pipeline, story_state as ss
from novelkit.config import load_config
from novelkit.db import DB
from test_creative_v2 import Model, BODY


class StoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("story", "故事", genre="玄幻")
        self.other = self.db.create_project("other", "另一本")
        self.project = dict(self.db.project("story"))
        self.cfg = load_config()
        self.cfg["writing"].update(creative_v2=True, arc_review_v2=True, save_chapter_files=False)
        for no in range(1, 7):
            self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline,text) VALUES(?,?,?,'planned',?,?)", (self.pid, no, f"第{no}章", '{"goal":"查访来客"}', BODY if no < 5 else ""))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def capture(self, no, *, causes=(), status="suspected", evidence="陆沉收起账本。", prior=None):
        llm = Mock()
        def response(system, user, **kw):
            payload = json.loads(user)
            eid = f"{no}:1"
            return dict(text_hash=payload["text_hash"], events=[dict(id=eid, description="收起账本", causes=list(causes), evidence=evidence)], beliefs=[dict(character="陆沉", topic="来客", claim="身份可疑", status=status, event_id=eid, evidence=evidence)])
        llm.json.side_effect = response
        ss.capture(self.db, self.pid, no, BODY, prior if prior is not None else ss.history(self.db, self.pid, no), llm)

    def arc_model(self, *, high=False, fabricated=False, stale=False):
        llm = Mock()
        def response(system, user, **kw):
            payload = json.loads(user)
            issues = [dict(severity="high", kind="重复", message="冲突停滞", fix="改变后果", chapter=2, evidence="虚构引文" if fabricated else "陆沉收起账本。")] if high else []
            return dict(versions={} if stale else payload["versions"], summary="发生了查访", expectation="来客身份", issues=issues)
        llm.json.side_effect = response
        return llm

    def test_state_separation_and_no_future_leakage(self):
        self.capture(1)
        state = ss.history(self.db, self.pid, 2)
        self.assertEqual(state["beliefs"][0]["status"], "suspected")
        self.assertEqual(state["events"][0]["id"], "1:1")
        self.assertFalse(ss.history(self.db, self.pid, 1)["events"])
        self.assertFalse(ss.history(self.db, self.other, 2)["events"])
        self.assertIn("不等于", ss.render(state))

    def test_bad_evidence_and_causal_reference_rejected(self):
        with self.assertRaises(ss.StoryError):
            self.capture(1, evidence="虚构引文")
        with self.assertRaises(ss.StoryError):
            self.capture(1, causes=["2:1"])
        with self.assertRaises(ss.StoryError):
            self.capture(1, status="omniscient")
        self.assertFalse(ss.history(self.db, self.pid, 2)["events"])

    def test_source_revision_invalidates_dependent_edges(self):
        self.capture(1)
        self.capture(2, causes=["1:1"], status="confirmed")
        self.assertEqual(len(ss.history(self.db, self.pid, 3)["events"]), 2)
        self.db.ex("UPDATE chapter SET text='新版本' WHERE project_id=? AND no=1", (self.pid,))
        self.db.commit()
        self.assertEqual(ss.history(self.db, self.pid, 3), {"events": [], "beliefs": []})

    def test_uncommitted_candidate_is_invisible(self):
        self.capture(5)
        self.assertFalse(ss.history(self.db, self.pid, 6)["events"])

    def test_arc_pass_is_cached_and_revision_invalidates(self):
        model = self.arc_model()
        ss.arc_review(self.db, self.pid, self.project, self.cfg, model, 5, ("第五章", BODY))
        ss.arc_review(self.db, self.pid, self.project, self.cfg, model, 5, ("第五章", BODY))
        self.assertEqual(model.json.call_count, 1)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=2", (BODY + "后来他回山了。", self.pid))
        self.db.commit()
        ss.arc_review(self.db, self.pid, self.project, self.cfg, model, 5, ("第五章", BODY))
        self.assertEqual(model.json.call_count, 2)

    def test_arc_missing_chapter_bad_evidence_and_stale_version(self):
        with self.assertRaises(ss.StoryError):
            ss.arc_review(self.db, self.pid, self.project, self.cfg, self.arc_model(), 5)
        for model in (self.arc_model(high=True, fabricated=True), self.arc_model(stale=True)):
            with self.assertRaises(ss.StoryError):
                ss.arc_review(self.db, self.pid, self.project, self.cfg, model, 5, ("第五章", BODY))
        self.assertFalse(self.db.val("SELECT COUNT(*) FROM run_log WHERE action='arc_review_v2'"))

    def test_previous_window_blocks_before_writing(self):
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=5", (BODY, self.pid))
        self.db.commit()
        model = self.arc_model(high=True)
        with self.assertRaisesRegex(pipeline.PipelineError, "跨章审核未通过"):
            pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 6, stream=False)
        model.text.assert_not_called()
        self.assertTrue(self.db.val("SELECT COUNT(*) FROM run_log WHERE action='arc_review_v2'"))
        self.assertFalse(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=6", (self.pid,)))

    def test_fifth_candidate_blocked_before_save(self):
        model = Model()
        arc = self.arc_model(high=True)
        with patch("novelkit.creative.assess", return_value={"issues": [], "blockers": []}), patch.object(model, "json", side_effect=lambda system, user, task: arc.json(system, user, task=task) if task == "arc_review" else Model.json(model, system, user, task=task)):
            with self.assertRaisesRegex(pipeline.PipelineError, "跨章审核"):
                pipeline.run_chapter(self.db, self.pid, self.project, self.cfg, model, 5, stream=False)
        self.assertFalse(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=5", (self.pid,)))


if __name__ == "__main__":
    unittest.main()
