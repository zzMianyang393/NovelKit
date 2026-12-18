"""Story context reservation: keep both kinds of version-valid memory accessible."""
import json
import unittest
from unittest.mock import patch

from novelkit import story_state as ss


class StoryContextBudgetTests(unittest.TestCase):
    def context(self, state, budget, outline=None):
        with patch.object(ss, "history", return_value=state):
            result = ss.context(None, 1, 50, outline or {}, budget)
        if budget >= len(json.dumps({"beliefs": [], "events": []})):
            self.assertLessEqual(len(json.dumps(result, ensure_ascii=False)), budget)
        return result

    def state(self):
        return {
            "beliefs": [dict(character="陆照", topic=f"认知{i}", claim="甲" * 110,
                             status="confirmed", event_id="1:1", evidence="原文") for i in range(40)],
            "events": [dict(id=f"{i}:1", description="乙" * 100, causes=[], evidence="原文") for i in range(1, 41)],
        }

    def test_dense_beliefs_and_events_both_recalled(self):
        state = self.state()
        result = self.context(state, 3000)
        self.assertTrue(result["beliefs"])
        self.assertTrue(result["events"])
        self.assertEqual(result["events"][0]["id"], "40:1")
        self.assertTrue(all("evidence" not in item for items in result.values() for item in items))
        self.assertEqual(result, self.context(state, 3000))

    def test_empty_category_releases_budget(self):
        state = self.state()
        for key, empty in (("events", "beliefs"), ("beliefs", "events")):
            result = self.context({key: state[key], empty: []}, 3000)
            self.assertGreater(len(json.dumps(result, ensure_ascii=False)), 2000)
            self.assertFalse(result[empty])

    def test_full_fit_and_relevance_order(self):
        state = self.state()
        state["beliefs"] = state["beliefs"][:3]
        state["events"] = state["events"][:3]
        result = self.context(state, 12000, {"goal": "陆照认知2"})
        self.assertEqual(len(result["beliefs"]), 3)
        self.assertEqual(len(result["events"]), 3)
        self.assertEqual(result["beliefs"][0]["topic"], "认知2")
        self.assertEqual(result["events"][0]["id"], "3:1")

    def test_small_budget_and_oversize_record(self):
        state = self.state()
        state["events"].append(dict(id="99:1", description="长" * 500, causes=[]))
        self.assertEqual(self.context(state, 0), {"beliefs": [], "events": []})
        result = self.context(state, 500)
        self.assertTrue(result["beliefs"])
        self.assertTrue(result["events"])
        self.assertNotIn("99:1", [x["id"] for x in result["events"]])

    def test_asymmetric_pair_that_fits_total_budget(self):
        state = self.state()
        state["events"] = [dict(id="1:1", description="长" * 320, causes=[])]
        result = self.context(state, 630)
        self.assertTrue(result["beliefs"])
        self.assertEqual(len(result["events"]), 1)

    def test_invalid_budget(self):
        for budget in (-1, 12001):
            with self.assertRaises(ss.StoryError):
                self.context(self.state(), budget)
