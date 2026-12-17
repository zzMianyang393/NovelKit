"""Synthetic large-library retrieval and strict context-budget checks."""
import json
import tempfile
import unittest
from pathlib import Path

from novelkit import craft_search as cs
from novelkit.db import DB, text_digest


class CraftSearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("book", "测试")
        self.db.ex("CREATE TABLE craft_case(id INTEGER PRIMARY KEY, project_id INTEGER, kind TEXT, payload TEXT, status TEXT, chapter_no INTEGER, version_hash TEXT)")
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add(self, situation="山门来客", tags=("来客",), status="approved", chapter=0, version="", pid=None, kind="case", preferred="通过试探表现怀疑"):
        data = dict(situation=situation, tags=list(tags), preferred=preferred, weak="反复解释", reason="推进冲突", evidence="不要传入原文")
        return self.db.ex("INSERT INTO craft_case(project_id,kind,payload,status,chapter_no,version_hash) VALUES(?,?,?,?,?,?)", (pid or self.pid, kind, json.dumps(data, ensure_ascii=False), status, chapter, version))

    def test_filter_and_rank(self):
        good = self.add()
        self.add(status="pending")
        self.add(chapter=5)
        self.add(pid=self.pid+1)
        self.add(situation="炼丹", tags=("丹药",))
        hits = cs.retrieve(self.db, self.pid, 5, "来客")
        self.assertEqual([h["id"] for h in hits], [good])
        self.assertNotIn("evidence", hits[0])

    def test_budget_counts_actual_serialized_list_and_skips_oversize(self):
        good = self.add()
        self.add(preferred="长"*2000)
        expected = cs.retrieve(self.db, self.pid, 1, "来客", limit=1, budget=8000)[0]
        self.assertGreater(len(expected["preferred"]), 1000)
        hits = cs.retrieve(self.db, self.pid, 1, "来客", limit=1, budget=200)
        self.assertEqual([h["id"] for h in hits], [good])
        exact = len(json.dumps(hits, ensure_ascii=False))
        self.assertEqual(cs.retrieve(self.db, self.pid, 1, "来客", budget=exact), hits)
        self.assertEqual(cs.retrieve(self.db, self.pid, 1, "来客", budget=exact-1), [])

    def test_stale_source_rejected_and_hash_lookup_reused(self):
        body = "正式正文"
        self.db.ex("INSERT INTO chapter(project_id,no,text) VALUES(?,?,?)", (self.pid, 1, body))
        a = self.add(chapter=1, version=text_digest(body))
        b = self.add(chapter=1, version=text_digest(body))
        self.add(chapter=1, version="stale")
        self.db.commit()
        queries = []
        self.db.conn.set_trace_callback(queries.append)
        hits = cs.retrieve(self.db, self.pid, 2, "来客", limit=2)
        self.db.conn.set_trace_callback(None)
        self.assertEqual([h["id"] for h in hits], [b, a])
        self.assertEqual(sum("SELECT text FROM chapter" in q for q in queries), 1)
        self.db.ex("UPDATE chapter SET text='改稿' WHERE project_id=? AND no=1", (self.pid,))
        self.assertEqual(cs.retrieve(self.db, self.pid, 2, "来客"), [])

    def test_thousand_chapter_library_avoids_unrelated_body_reads(self):
        for no in range(1, 1001):
            body = "正文" * 1500 + str(no)
            self.db.ex("INSERT INTO chapter(project_id,no,text) VALUES(?,?,?)", (self.pid, no, body))
            self.add(situation="炼丹", tags=("丹药",), chapter=no, version=text_digest(body))
        good = self.add()
        self.db.commit()
        queries = []
        self.db.conn.set_trace_callback(queries.append)
        self.assertEqual([h["id"] for h in cs.retrieve(self.db, self.pid, 1001, "来客")], [good])
        self.db.conn.set_trace_callback(None)
        self.assertFalse(any("SELECT text FROM chapter" in q for q in queries))

    def test_profile_priority_and_case_limit(self):
        profile = self.add(kind="profile")
        self.add()
        self.assertEqual([h["id"] for h in cs.retrieve(self.db, self.pid, 1, "来客", limit=0)], [profile])
        with self.assertRaises(ValueError):
            cs.retrieve(self.db, self.pid, 1, "来客", limit=True)


if __name__ == "__main__":
    unittest.main()
