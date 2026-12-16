"""Task routes and provider-reported token counts, never synthetic usage."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import model_usage
from novelkit.llm import OpenAICompat, LLMError


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "usage.jsonl"
        self.llm = OpenAICompat({"base_url": "https://example.invalid/v1", "model": "writer", "extract_model": "extractor", "task_models": {"review_editor": "reviewer"}, "stream_usage": True})
        self.llm.usage_log = self.path

    def tearDown(self):
        self.tmp.cleanup()

    def response(self, payload):
        return io.BytesIO(json.dumps(payload).encode())

    def test_routes_and_provider_usage(self):
        answer = {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        with patch("novelkit.llm.urllib.request.urlopen", side_effect=lambda *a, **k: self.response(answer)) as call:
            self.llm.json("secret prompt", "private book", task="review_editor")
            self.llm.json("system", "user", task="extract")
            self.llm.text("system", "user", task="write")
        models = [json.loads(c.args[0].data)["model"] for c in call.call_args_list]
        self.assertEqual(models, ["reviewer", "extractor", "writer"])
        report = model_usage.summarize(self.path)
        self.assertEqual(report["calls"], 3)
        self.assertEqual(report["groups"]["reviewer"]["review_editor"]["reported_tokens"]["total_tokens"], 15)
        self.assertNotIn("secret prompt", self.path.read_text())
        self.assertNotIn("private book", self.path.read_text())

    def test_stream_usage_without_fabrication(self):
        chunks = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: {"choices":[],"usage":{"prompt_tokens":7,"completion_tokens":1,"total_tokens":8}}\n\ndata: [DONE]\n'
        with patch("novelkit.llm.urllib.request.urlopen", side_effect=lambda *a, **k: io.BytesIO(chunks)) as call:
            self.assertEqual(self.llm.text("s", "u", stream=True), "ok")
        self.assertEqual(json.loads(call.call_args.args[0].data)["stream_options"], {"include_usage": True})
        with patch("novelkit.llm.urllib.request.urlopen", return_value=self.response({"choices": [{"message": {"content": "ok"}}]})):
            self.llm.text("s", "u")
        report = model_usage.summarize(self.path)
        self.assertEqual(report["missing_usage"], 1)
        self.assertEqual(report["groups"]["writer"]["write"]["reported_tokens"]["total_tokens"], 8)

    def test_failed_call_is_recorded_without_tokens(self):
        with patch.object(self.llm, "_post", side_effect=LLMError("HTTP 401 private details")):
            with self.assertRaises(LLMError):
                self.llm.text("s", "u")
        group = model_usage.summarize(self.path)["groups"]["writer"]["write"]
        self.assertEqual(group["failed"], 1)
        self.assertEqual(group["reported_tokens"], {})
        self.assertNotIn("private details", self.path.read_text())

    def test_bad_log_line_and_invalid_token_values(self):
        self.path.write_text('broken\n', encoding="utf-8")
        model_usage.record(self.path, "write", "writer", "ok", 1, {"prompt_tokens": True, "completion_tokens": -5})
        report = model_usage.summarize(self.path)
        self.assertEqual(report["bad_lines"], 1)
        self.assertEqual(report["missing_usage"], 1)


if __name__ == "__main__":
    unittest.main()
