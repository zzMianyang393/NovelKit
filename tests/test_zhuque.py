"""离线验证朱雀请求格式、结果解析及报错脱敏。"""
import json
import os
import unittest
from unittest.mock import patch

from novelkit.zhuque import ZhuqueError, classify, require_key


KEY = "mock-key"
TEXT = "未公开的测试文本\n\n第二段"


class ZhuqueTests(unittest.TestCase):
    def setUp(self):
        mock = patch("novelkit.zhuque.http.client.HTTPSConnection")
        self.connect = mock.start()
        self.addCleanup(mock.stop)
        self.conn = self.connect.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.data = {
            "status": "success", "labels_ratio": {"0": 0, "1": 0.75, "2": 0.25},
            "segment_labels": [
                {"text": "未公开的测试文本", "label": 1, "conf": 0.99, "order": 1, "position": [0, 8]},
                {"text": "第二段", "label": 2, "conf": 0.5, "order": 2, "position": [10, 13]},
            ],
            "usage": {"total_tokens": 50}, "makers_models_usage": {"total_tokens": 30},
        }

    def classify_mock(self, data):
        self.response.read.return_value = json.dumps(data, ensure_ascii=False).encode()
        return classify(TEXT, KEY)

    def test_key_and_empty_body_checked_before_connecting(self):
        with patch.dict(os.environ, {"MAKERS_MODELS_KEY": "  mock-key  "}):
            self.assertEqual(require_key(), KEY)
            del os.environ["MAKERS_MODELS_KEY"]
            with self.assertRaisesRegex(ZhuqueError, "MAKERS_MODELS_KEY"):
                require_key()
        for text, key in [(TEXT, " "), (TEXT, "bad\r\nvalue"), (" \n ", KEY)]:
            with self.assertRaises(ZhuqueError):
                classify(text, key)
        self.connect.assert_not_called()

    def test_official_endpoint_body_ratios_segments_and_makers_usage(self):
        result = self.classify_mock(self.data)
        self.connect.assert_called_once_with("ai-gateway.edgeone.link", timeout=60)
        method, path, body, headers = self.conn.request.call_args.args
        self.assertEqual((method, path), ("POST", "/v1/providers/zhuque-text/classify"))
        self.assertEqual(headers["Authorization"], "Bearer mock-key")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(json.loads(body), {"text": TEXT, "is_merge": False})
        self.assertEqual(result, {"human": 0.0, "ai": 0.75, "suspected": 0.25,
                                  "tokens": 30, "segments": self.data["segment_labels"]})
        self.conn.close.assert_called_once()

    def test_no_model_usage_fallback(self):
        del self.data["makers_models_usage"]
        self.assertIsNone(self.classify_mock(self.data)["tokens"])
        self.data["makers_models_usage"] = {"total_tokens": 0}
        self.assertEqual(self.classify_mock(self.data)["tokens"], 0)

    def test_later_segment_keeps_offset_and_shorter_length(self):
        self.data["segment_labels"][1]["position"] = [10, 3]
        self.assertEqual(self.classify_mock(self.data)["segments"][1]["position"], [10, 3])
        self.data["segment_labels"][1]["position"] = [10, -3]
        self.assertNotIn("position", self.classify_mock(self.data)["segments"][1])

    def test_malformed_success_rejected(self):
        values = [
            None, {}, {"0": 1, "1": 0}, {"0": True, "1": 0, "2": 0},
            {"0": -1, "1": 2, "2": 0}, {"0": 0, "1": 0, "2": 0},
            {"0": float("nan"), "1": 1, "2": 0},
        ]
        for ratios in values:
            with self.subTest(ratios=ratios), self.assertRaises(ZhuqueError):
                self.classify_mock(dict(self.data, labels_ratio=ratios))
        seg = self.data["segment_labels"][0]
        for items in [None, [], [{}], [dict(seg, label=3)], [dict(seg, conf=2)], [dict(seg, text=1)]]:
            with self.subTest(items=items), self.assertRaises(ZhuqueError):
                self.classify_mock(dict(self.data, segment_labels=items))

    def test_redirect_and_http_errors_never_follow_or_retry(self):
        for status in (302, 307, 401, 429, 500):
            self.response.status = status
            with self.subTest(status=status), self.assertRaisesRegex(ZhuqueError, str(status)):
                classify(TEXT, KEY)
            self.conn.request.assert_called_once()
            self.conn.close.assert_called_once()
            self.response.read.assert_not_called()
            self.conn.reset_mock()

    def test_service_parse_and_network_errors_hide_sensitive_details(self):
        message = KEY + TEXT
        self.response.read.side_effect = [
            json.dumps({"status": "error", "msg": message}).encode(),
            message.encode(), TimeoutError(message),
        ]
        for _ in range(3):
            with self.assertRaises(ZhuqueError) as raised:
                classify(TEXT, KEY)
            self.assertNotIn(KEY, str(raised.exception))
            self.assertNotIn(TEXT.splitlines()[0], str(raised.exception))
        self.assertEqual(self.conn.request.call_count, 3)
        self.assertEqual(self.conn.close.call_count, 3)
