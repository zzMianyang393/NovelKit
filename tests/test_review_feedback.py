"""Carry nonblocking review findings forward only from accepted current text."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import creative, learning
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from test_creative_v2 import BODY, FIXED, PLAN


class FeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("feedback", "反馈测试")
        self.db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,1,'旧章',?)", (self.pid, BODY))
        self.db.commit()
        self.issue = dict(severity="mid", kind="节奏", evidence="陆沉收起账本。", message="不要重复查账", fix="改用资格竞争")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def log(self, run, body=BODY, *, accepted=True, attempt=0, issues=None, blockers=None):
        base = dict(run_id=run, chapter=1, attempt=attempt, text_hash=text_digest(body))
        with self.db.transaction():
            self.db.log(self.pid, "creative_v2", json.dumps(dict(base, stage="assessed", report={"issues": [self.issue] if issues is None else issues, "blockers": [] if blockers is None else blockers}), ensure_ascii=False))
            if accepted:
                self.db.log(self.pid, "creative_v2", json.dumps(dict(base, stage="accepted")))

    def test_current_accepted_only_deduplicates_and_verifies_evidence(self):
        self.log("first", issues=[self.issue, self.issue, dict(self.issue, evidence="虚构引文")])
        self.log("unaccepted", accepted=False, issues=[dict(self.issue, message="不能引用")])
        self.log("stale", FIXED, issues=[dict(self.issue, message="旧版本")])
        out = learning.review_feedback(self.db, self.pid, 2)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["message"], "不要重复查账")
        self.assertEqual(out[0]["version"], text_digest(BODY))
        self.assertEqual(learning.review_feedback(self.db, self.pid, 1), [])
        self.assertEqual(learning.review_feedback(self.db, self.pid, 5), [])

    def test_revised_or_blocked_report_is_not_used(self):
        self.log("first")
        self.log("new", blockers=[self.issue])
        self.assertEqual(learning.review_feedback(self.db, self.pid, 2), [])
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (FIXED, self.pid))
        self.db.commit()
        self.assertEqual(learning.review_feedback(self.db, self.pid, 2), [])

    def test_exact_serialized_budget(self):
        self.log("first")
        items = learning.review_feedback(self.db, self.pid, 2)
        n = len(json.dumps(items, ensure_ascii=False))
        self.assertEqual(learning.review_feedback(self.db, self.pid, 2, n), items)
        self.assertEqual(learning.review_feedback(self.db, self.pid, 2, n-1), [])
        with self.assertRaises(ValueError):
            learning.review_feedback(self.db, self.pid, 2, True)

    def test_feedback_reaches_plan_writer_and_planned_log(self):
        self.log("first")
        cfg = load_config(Path(self.tmp.name) / "missing.json")
        cfg["writing"].update(review_feedback_v2=True, creative_v2=True)
        llm = Mock()
        project = dict(self.db.project("feedback"))
        with patch("novelkit.creative.plan", return_value=PLAN) as plan, patch("novelkit.creative.agents.write", return_value=FIXED) as write, patch("novelkit.creative.assess", return_value={"issues":[],"blockers":[]}):
            creative.compose(self.db, self.pid, project, cfg, llm, 2, "新章", {"outline":{}}, [], stream=False)
        self.assertIn("改用资格竞争", plan.call_args.args[2])
        self.assertIn("改用资格竞争", write.call_args.kwargs["extra"])
        r = json.loads(self.db.val("SELECT detail FROM run_log WHERE action='creative_v2' AND detail LIKE '%planned%' ORDER BY id DESC LIMIT 1"))
        self.assertEqual(r["review_feedback"][0]["chapter"], 1)


if __name__ == "__main__":
    unittest.main()
