"""Local route validation and credential isolation; no live API calls."""
import json
import os
import unittest
from unittest.mock import patch

from novelkit import provider_routes


class RouteTests(unittest.TestCase):
    def cfg(self, **overrides):
        provider = dict(base_url="https://review.example/v1", model="reviewer", api_key_env="NOVEL_TEST_REVIEW_KEY")
        provider.update(overrides)
        return dict(api_key="default-secret", providers={"review": provider}, task_providers={"review_editor": "review"})

    def test_independent_credentials_and_signature(self):
        with patch.dict(os.environ, {"NOVEL_TEST_REVIEW_KEY": "review-secret"}):
            routes, public = provider_routes.resolve(self.cfg())
        self.assertEqual(routes["review_editor"]["api_key"], "review-secret")
        self.assertEqual(public["review_editor"]["model"], "reviewer")
        self.assertNotIn("secret", json.dumps(public))
        self.assertNotIn("write", routes)

    def test_missing_key_and_insecure_endpoint_rejected(self):
        with patch.dict(os.environ, {"NOVEL_TEST_REVIEW_KEY": ""}):
            with self.assertRaises(ValueError):
                provider_routes.resolve(self.cfg())
        with self.assertRaises(ValueError):
            provider_routes.resolve(self.cfg(base_url="http://remote.example/v1"))
        with self.assertRaises(ValueError):
            provider_routes.resolve(self.cfg(base_url="https://secret@review.example/v1"))
        with self.assertRaises(ValueError):
            provider_routes.resolve(self.cfg(api_key="unsafe-inline"))

    def test_local_endpoint_and_invalid_route(self):
        routes, _ = provider_routes.resolve(self.cfg(base_url="http://127.0.0.1:8000/v1", api_key_env=""))
        self.assertEqual(routes["review_editor"]["api_key"], "")
        with self.assertRaises(ValueError):
            provider_routes.resolve(dict(task_providers={"write": "missing"}))
        self.assertEqual(provider_routes.resolve({}), ({}, {}))


if __name__ == "__main__":
    unittest.main()
