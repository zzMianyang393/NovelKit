"""P0 regression tests: failed reviews and unreviewed rewrites must not be committed."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from novelkit import agents, pipeline
from novelkit.config import load_config
from novelkit.db import DB
from novelkit.llm import BaseLLM, LLMError


BODY = "陆沉收起账本，意识到前路还有变数。他决定先查清山门来客的身份，再向姜璃说明自己的安排。" * 7
REVISED = "陆沉没有立刻开门。他先让姜璃退后，自己拿起账本核对来人的身份，随后决定绕到后山查看。" * 7


class ReviewLLM(BaseLLM):
    def __init__(self, reviews, *, revised=REVISED):
        self.reviews = iter(reviews)
        self.revised = revised
        self.review_calls = 0
        self.revise_calls = 0

    def text(self, system, user, *, task="", stream=False):
        if task == "write":
            return BODY
        if task == "revise":
            self.revise_calls += 1
            return self.revised
        raise AssertionError(f"unexpected text task {task}")

    def json(self, system, user, *, task=""):
        if task != "critique":
            raise AssertionError(f"unexpected json task {task}")
        self.review_calls += 1
        value = next(self.reviews)
        if isinstance(value, Exception):
            raise value
        return value


class ReviewQualityGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.before = os.getcwd()
        os.chdir(self.tmp.name)
        self.db = DB(Path(self.tmp.name) / "data" / "novel.db")
        self.pid = self.db.create_project("test", "审稿测试")
        self.project = dict(self.db.project("test"))
        self.db.ex(
            "INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,?,'planned',?)",
            (self.pid, "审稿测试", '{"goal":"审稿校验"}'),
        )
        self.db.commit()
        self.cfg = load_config()
        self.cfg["writing"].update({"critique": True, "auto_revise": True, "min_score": 60})

    def tearDown(self):
        self.db.close()
        os.chdir(self.before)
        self.tmp.cleanup()

    def _run(self, llm, scores=None):
        if scores is None:
            scores = [{"passed": True}]
        with mock.patch("novelkit.scorer.score_chapter", side_effect=scores):
            with mock.patch("novelkit.scorer.format_score_report", return_value="test-score"):
                with mock.patch("novelkit.pipeline._run_extract_for_saved", return_value=({}, "")):
                    return pipeline.run_chapter(
                        self.db, self.pid, self.project, self.cfg, llm, 1, stream=False
                    )

    def _assert_not_saved(self):
        self.assertFalse(
            self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,), "")
        )

    def test_critique_network_failure_blocks_commit(self):
        llm = ReviewLLM([TimeoutError("review offline")])
        with self.assertRaisesRegex(pipeline.PipelineError, "审稿失败"):
            self._run(llm)
        self._assert_not_saved()
        self.assertEqual(llm.review_calls, 1)

    def test_invalid_critique_payload_blocks_commit(self):
        llm = ReviewLLM([{"issues": "none"}])
        with self.assertRaisesRegex(pipeline.PipelineError, "审稿失败"):
            self._run(llm)
        self._assert_not_saved()

    def test_invalid_issue_item_is_not_dropped(self):
        llm = ReviewLLM([{"issues": [{}]}])
        with self.assertRaises(LLMError):
            agents.critique(llm, "context", BODY)

    def test_review_blocks_if_auto_revise_disabled(self):
        self.cfg["writing"]["auto_revise"] = False
        llm = ReviewLLM([{"issues": [{"severity": "high", "message": "人物行为矛盾"}]}])
        with self.assertRaisesRegex(pipeline.PipelineError, "自动修订已禁用"):
            self._run(llm)
        self._assert_not_saved()

    def test_rewrite_still_has_serious_issue_blocks_commit(self):
        bad = {"issues": [{"severity": "high", "message": "重大逻辑漏洞"}]}
        llm = ReviewLLM([bad, bad])
        with self.assertRaisesRegex(pipeline.PipelineError, "最终复审仍有阻断问题"):
            self._run(llm)
        self._assert_not_saved()
        self.assertEqual(llm.review_calls, 2)
        self.assertEqual(llm.revise_calls, 1)

    def test_score_rewrite_is_also_reviewed(self):
        bad = {"issues": [{"severity": "high", "message": "修改后出现人物漏洞"}]}
        llm = ReviewLLM([{"issues": []}, bad])
        scores = [{"passed": False, "vetoes": [], "deductions": []}, {"passed": True}]
        with self.assertRaisesRegex(pipeline.PipelineError, "最终复审仍有阻断问题"):
            self._run(llm, scores)
        self._assert_not_saved()
        self.assertEqual(llm.review_calls, 2)

    def test_clean_final_review_allows_commit(self):
        bad = {"issues": [{"severity": "high", "message": "重大逻辑漏洞"}]}
        llm = ReviewLLM([bad, {"issues": []}])
        self._run(llm)
        self.assertEqual(llm.review_calls, 2)
        self.assertEqual(
            self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,)),
            REVISED,
        )


if __name__ == "__main__":
    unittest.main()
