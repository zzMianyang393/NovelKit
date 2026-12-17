"""Real adapter request construction with simulated HTTP and shared budget."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import model_usage
from novelkit.llm import OpenAICompat, BudgetError, LLMError


class RoutedApiTests(unittest.TestCase):
    def adapter(self, **kw):
        cfg = dict(base_url="https://writer.example/v1", model="writer", api_key="writer-secret",
                   providers={"review": dict(base_url="https://review.example/v1", model="reader", api_key_env="NOVEL_TEST_REVIEW_KEY", max_tokens=1200)},
                   task_providers={"review_editor": "review"})
        cfg.update(kw)
        with patch.dict(os.environ, {"NOVEL_TEST_REVIEW_KEY": "review-secret"}):
            return OpenAICompat(cfg)

    def test_route_endpoint_key_model_and_usage(self):
        llm = self.adapter(task_models={"review_editor": "unused"})
        answer = {"choices": [{"message": {"content": "{}"}}], "usage": {"total_tokens": 12}}
        with tempfile.TemporaryDirectory() as td:
            llm.usage_log = Path(td) / "usage.jsonl"
            with patch("novelkit.llm.urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(json.dumps(answer).encode())) as call:
                llm.json("s", "u", task="review_editor")
                llm.text("s", "u", task="write")
            routed, default = [c.args[0] for c in call.call_args_list]
            self.assertEqual(routed.full_url, "https://review.example/v1/chat/completions")
            self.assertEqual(routed.get_header("Authorization"), "Bearer review-secret")
            self.assertEqual(json.loads(routed.data)["model"], "reader")
            self.assertEqual(json.loads(routed.data)["max_tokens"], 1200)
            self.assertEqual(default.full_url, "https://writer.example/v1/chat/completions")
            self.assertEqual(default.get_header("Authorization"), "Bearer writer-secret")
            self.assertEqual(model_usage.summarize(llm.usage_log)["groups"]["review:reader"]["review_editor"]["reported_tokens"]["total_tokens"], 12)
            self.assertNotIn("secret", llm.usage_log.read_text())
        self.assertEqual(llm.reported_tokens, 24)

    def test_shared_request_budget(self):
        llm = self.adapter(max_api_attempts=1)
        with patch.object(llm, "_post", return_value="{}") as post:
            llm.json("s", "u", task="review_editor")
            with self.assertRaises(BudgetError):
                llm.text("s", "u", task="write")
        self.assertEqual(post.call_count, 1)

    def test_routed_failure_never_falls_back_to_default(self):
        llm = self.adapter()
        with patch.object(llm, "_post", side_effect=LLMError("HTTP 401")) as post:
            with self.assertRaises(LLMError):
                llm.json("s", "u", task="review_editor")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.args[2]["alias"], "review")

    def test_routed_stream_uses_same_endpoint(self):
        llm = self.adapter()
        data = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n'
        with patch("novelkit.llm.urllib.request.urlopen", return_value=io.BytesIO(data)) as call:
            self.assertEqual(llm.text("s", "u", task="review_editor", stream=True), "ok")
        self.assertEqual(call.call_args.args[0].full_url, "https://review.example/v1/chat/completions")


if __name__ == "__main__":
    unittest.main()
