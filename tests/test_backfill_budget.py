"""Historical backfill, version dependency and API budget regressions."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from novelkit import backfill, pipeline, story_state as ss
from novelkit.config import load_config
from novelkit.db import DB
from novelkit.llm import BudgetError, LLMError, MockLLM, OpenAICompat
from test_creative_v2 import BODY, FIXED


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("history", "历史测试")
        self.cfg = load_config()
        for no in (1, 2):
            self.db.ex("INSERT INTO chapter(project_id,no,title,text,outline) VALUES(?,?,?,?,?)", (self.pid, no, str(no), BODY, '{}'))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def model(self, description="收起账本", mutate=False):
        model = Mock()
        def respond(system, user, **kw):
            p = json.loads(user)
            no = p["chapter"]
            if mutate:
                self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=?", (FIXED, self.pid, no))
                self.db.commit()
            return dict(text_hash=p["text_hash"], events=[dict(id=f"{no}:1", description=description, causes=["1:1"] if no == 2 else [], evidence="陆沉收起账本。")], beliefs=[])
        model.json.side_effect = respond
        return model

    def test_backfill_no_text_changes_and_resume(self):
        self.assertEqual([r["status"] for r in backfill.status(self.db, self.pid, 1, 2)], ["needs_backfill"] * 2)
        model = self.model()
        backfill.run(self.db, self.pid, self.cfg, model, 1, 2)
        backfill.run(self.db, self.pid, self.cfg, model, 1, 2)
        self.assertEqual(model.json.call_count, 2)
        self.assertEqual([r["text"] for r in self.db.q("SELECT text FROM chapter ORDER BY no")], [BODY, BODY])
        self.assertEqual(len(ss.history(self.db, self.pid, 3)["events"]), 2)

    def test_reextraction_invalidates_changed_event_dependency(self):
        backfill.run(self.db, self.pid, self.cfg, self.model(), 1, 2)
        ss.capture(self.db, self.pid, 1, BODY, {"events": [], "beliefs": []}, self.model("不同解释"), require_current=True)
        self.assertEqual([r["id"] for r in ss.history(self.db, self.pid, 3)["events"]], ["1:1"])
        self.assertEqual(backfill.status(self.db, self.pid, 2, 2)[0]["status"], "needs_backfill")
        backfill.run(self.db, self.pid, self.cfg, self.model(), 2, 2)
        self.assertEqual(len(ss.history(self.db, self.pid, 3)["events"]), 2)

    def test_concurrent_source_change_rejected(self):
        with self.assertRaises(ss.StoryError):
            backfill.run(self.db, self.pid, self.cfg, self.model(mutate=True), 1, 1)
        self.assertFalse(self.db.val("SELECT COUNT(*) FROM run_log WHERE action='story_state_v2'"))

    def test_missing_body_and_mock_are_blocked(self):
        with self.assertRaises(ValueError):
            backfill.run(self.db, self.pid, self.cfg, MockLLM(), 1, 1)
        with self.assertRaises(ValueError):
            backfill.status(self.db, self.pid, 1, 21)
        with self.assertRaises(ValueError):
            backfill.run(self.db, self.pid, self.cfg, self.model(), 3, 3)

    def test_prior_revision_invalidates_even_unlinked_snapshot(self):
        backfill.run(self.db, self.pid, self.cfg, self.model(), 1, 2)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1", (FIXED, self.pid))
        self.db.commit()
        self.assertEqual([r["status"] for r in backfill.status(self.db, self.pid, 1, 2)], ["needs_backfill"] * 2)
        self.assertEqual(ss.history(self.db, self.pid, 3)["events"], [])

    def test_batch_returns_error_on_quality_or_budget_stop(self):
        project = dict(self.db.project("history"))
        with patch("novelkit.pipeline.run_chapter", side_effect=BudgetError("限额")) as run:
            result = pipeline.run_batch(self.db, self.pid, project, self.cfg, Mock(), 3, start=1, stream=False)
        self.assertEqual(result["stopped_on_error"], 1)
        self.assertEqual(run.call_count, 1)


class BudgetTests(unittest.TestCase):
    def adapter(self, **limits):
        return OpenAICompat(dict(base_url="https://example.invalid/v1", **limits))

    def test_request_cap_counts_failed_attempts(self):
        llm = self.adapter(max_api_attempts=1)
        with patch.object(llm, "_post", side_effect=LLMError("HTTP 500")) as post, patch("novelkit.llm.time.sleep"):
            with self.assertRaises(BudgetError):
                llm.text("s", "u")
        self.assertEqual(post.call_count, 1)

    def test_reported_token_threshold_and_unknown_usage(self):
        llm = self.adapter(max_reported_tokens=10)
        def respond(*args):
            llm._last_usage = {"prompt_tokens": 8, "completion_tokens": 4}
            return "ok"
        with patch.object(llm, "_post", side_effect=respond) as post:
            self.assertEqual(llm.text("s", "u"), "ok")
            with self.assertRaises(BudgetError):
                llm.text("s", "u")
        self.assertEqual(llm.reported_tokens, 12)
        self.assertEqual(post.call_count, 1)
        llm = self.adapter(max_reported_tokens=10)
        with patch.object(llm, "_post", return_value="ok") as post:
            llm.text("s", "u")
            with self.assertRaises(BudgetError):
                llm.text("s", "u")
        self.assertEqual(llm.unknown_usage, 1)
        self.assertEqual(post.call_count, 1)

    def test_invalid_budget_rejected(self):
        for value in (-1, True, 1.5):
            with self.assertRaises(ValueError):
                self.adapter(max_api_attempts=value)


if __name__ == "__main__":
    unittest.main()
