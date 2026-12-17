"""Version-verified feedback outcomes and conflict comparisons, diagnostic only."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import creative, progress_review as pr
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from novelkit.llm import LLMError
from test_creative_v2 import BODY, FIXED, PLAN


class ProgressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("progress", "诊断测试")
        self.db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,1,'旧章',?)", (self.pid, BODY))
        self.db.commit()
        self.feedback = [dict(chapter=1, version=text_digest(BODY), severity="mid", kind="节奏", message="重复查账", evidence="陆沉收起账本。", fix="改用资格竞争")]

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def payload(self):
        return pr.build_payload(self.db, self.pid, 2, FIXED, self.feedback)

    def response(self, p):
        return dict(chapter=p["chapter"], text_hash=p["text_hash"], basis=p["basis"],
                    feedback_results=[dict(id=f["id"], status="partly_addressed", reason="有选择但仍围绕账本", evidence="陆沉收起账本。") for f in p["feedback"]],
                    comparisons=[dict(chapter=int(ch), axes=dict(initiator="same", mechanism="different", outcome="different"), reason="发端相似但改变了选择", prior_evidence="陆沉收起账本。", current_evidence="陆沉收起账本。") for ch in p["prior"]])

    def test_payload_filters_stale_feedback_and_uses_real_prior(self):
        self.assertEqual(len(self.payload()["feedback"]), 1)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (FIXED, self.pid))
        self.db.commit()
        p = self.payload()
        self.assertEqual(p["feedback"], [])
        self.assertEqual(p["prior"]["1"]["body"], FIXED)

    def test_comparison_classification_and_feedback_coverage(self):
        p = self.payload()
        r = self.response(p)
        self.assertEqual(pr.validate(r, p)["comparisons"][0]["similarity"], "partial")
        for axis in pr.AXES:
            r["comparisons"][0]["axes"][axis] = "same"
        self.assertEqual(pr.validate(r, p)["comparisons"][0]["similarity"], "repeated")
        r["feedback_results"] = []
        with self.assertRaises(ValueError):
            pr.validate(r, p)

    def test_bad_basis_or_quotes_or_chapter_rejected(self):
        p = self.payload()
        for field in ("basis", "prior_evidence", "current_evidence", "chapter"):
            r = self.response(p)
            if field == "basis":
                r[field] = "stale"
            else:
                r["comparisons"][0][field] = "not found"
            with self.assertRaises(ValueError):
                pr.validate(r, p)

    def test_invalid_model_result_is_explicitly_unavailable(self):
        llm = Mock()
        llm.json.return_value = {}
        self.assertEqual(pr.audit(self.db, self.pid, 2, FIXED, self.feedback, llm)["status"], "unavailable")
        llm.json.side_effect = LLMError("中断")
        with self.assertRaises(LLMError):
            pr.audit(self.db, self.pid, 2, FIXED, self.feedback, llm)

    def test_pipeline_preserves_quality_gate_and_logs_diagnostic(self):
        cfg = load_config(Path(self.tmp.name) / "missing.json")
        cfg["writing"].update(creative_v2=True, progress_review_v2=True, review_feedback_v2=True)
        llm = Mock()
        llm.json.side_effect = lambda system, user, **kw: self.response(json.loads(user))
        with patch("novelkit.creative.learning.review_feedback", return_value=self.feedback), patch("novelkit.creative.plan", return_value=PLAN), patch("novelkit.creative.agents.write", return_value=FIXED), patch("novelkit.creative.assess", return_value={"issues":[], "blockers":[]}):
            body, _ = creative.compose(self.db, self.pid, dict(self.db.project("progress")), cfg, llm, 2, "新章", {"outline":{}}, [], stream=False)
        self.assertEqual(body, FIXED)
        self.assertEqual(llm.json.call_args.kwargs["task"], "progress_review")
        rows = [json.loads(r["detail"]) for r in self.db.q("SELECT detail FROM run_log WHERE action='creative_v2'")]
        self.assertEqual(next(r for r in rows if r["stage"] == "progress_review")["report"]["status"], "reviewed")
        self.assertEqual(rows[-1]["stage"], "accepted")


if __name__ == "__main__":
    unittest.main()
