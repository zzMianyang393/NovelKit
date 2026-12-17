"""Compact story-version chains preserve legacy compatibility and invalidation."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from novelkit import backfill, story_state as ss
from novelkit.db import DB, text_digest


class PrefixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("prefix", "版本链测试")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add(self, no):
        body = "陆沉收起账本，记下新的线索。" + str(no)
        self.db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,?,?,?)", (self.pid, no, str(no), body))
        return body

    def event(self, no, body):
        return dict(id=f"{no}:1", description="记下线索", causes=[], evidence="陆沉收起账本")

    def test_new_capture_and_old_record_compatible(self):
        body1, body2 = self.add(1), self.add(2)
        self.db.commit()
        ss._log(self.db, self.pid, "story_state_v2", dict(chapter=1, text_hash=text_digest(body1),
                prior_versions={}, dependencies={}, events=[self.event(1, body1)], beliefs=[]))
        model = Mock()
        model.json.return_value = dict(text_hash=text_digest(body2), events=[self.event(2, body2)], beliefs=[])
        ss.capture(self.db, self.pid, 2, body2, ss.history(self.db, self.pid, 2), model, require_current=True)
        row = next(ss._records(self.db, self.pid, "story_state_v2"))
        self.assertEqual(len(row["prior_digest"]), 64)
        self.assertNotIn("prior_versions", row)
        self.assertEqual(len(ss.history(self.db, self.pid, 3)["events"]), 2)
        self.assertEqual(backfill.status(self.db, self.pid, 1, 2), [{"chapter":1,"status":"current"},{"chapter":2,"status":"current"}])
        self.db.ex("UPDATE chapter SET text='修订正文' WHERE project_id=? AND no=1", (self.pid,))
        self.db.commit()
        self.assertEqual(ss.history(self.db, self.pid, 3)["events"], [])

    def test_prefix_order_gap_and_hash_sensitive(self):
        a = {"1":"a", "2":"b", "10":"c"}
        self.assertEqual(ss._prefix_digest(a), ss._prefix_digest({"10":"c","2":"b","1":"a"}))
        self.assertNotEqual(ss._prefix_digest(a), ss._prefix_digest({"1":"a","10":"c"}))
        self.assertNotEqual(ss._prefix_digest(a), ss._prefix_digest(dict(a, **{"2":"x"})))

    def test_thousand_chapter_version_metadata_and_replay(self):
        versions, compact_bytes, legacy_bytes = {}, 0, 0
        prefix = ss._prefix_digest({})
        for no in range(1, 1001):
            body = self.add(no)
            h = text_digest(body)
            compact = {"prior_digest": prefix}
            legacy = {"prior_versions": versions}
            compact_bytes += len(json.dumps(compact))
            legacy_bytes += len(json.dumps(legacy))
            self.db.log(self.pid, "story_state_v2", json.dumps(dict(chapter=no, text_hash=h,
                        **compact, dependencies={}, events=[self.event(no, body)], beliefs=[]), ensure_ascii=False))
            versions[str(no)] = h
            prefix = ss._prefix_step(prefix, no, h)
        self.db.commit()
        self.assertEqual(prefix, ss._prefix_digest(versions))
        self.assertLess(compact_bytes, legacy_bytes / 100)
        self.assertEqual(len(ss.history(self.db, self.pid, 1001)["events"]), 1000)
        self.db.ex("UPDATE chapter SET text='改写' WHERE project_id=? AND no=500", (self.pid,))
        self.db.commit()
        self.assertEqual(len(ss.history(self.db, self.pid, 1001)["events"]), 499)


if __name__ == "__main__":
    unittest.main()
