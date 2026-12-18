"""Distinct same-title events must survive extraction and replay."""
import tempfile
import unittest
from pathlib import Path
from novelkit.db import DB
from novelkit.knowledge import add_event


class TimelineEventIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "test.db")
        self.pid = self.db.create_project("test", "测试")
        self.other = self.db.create_project("other", "另一本")
        self.item = dict(title="获得", detail="取得一块石头", participants=["甲"],
                         story_time="晨", location="山", thread="道具", importance=4)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_same_title_different_content_and_holder(self):
        a = add_event(self.db, self.pid, self.item, 1)
        b = add_event(self.db, self.pid, dict(self.item, detail="取得一把剑"), 1)
        c = add_event(self.db, self.pid, dict(self.item, participants=["乙"]), 1)
        self.assertEqual(len({a,b,c}), 3)
        self.assertEqual([r['seq'] for r in self.db.q("SELECT seq FROM timeline_event ORDER BY seq")], [1,2,3])
        self.assertEqual(self.db.val("SELECT count(*) FROM chunk WHERE kind='event'"), 3)

    def test_replay_normalized_content_is_idempotent(self):
        a = add_event(self.db, self.pid, self.item, 1)
        b = add_event(self.db, self.pid, dict(self.item, title=" 获得 ", participants="甲", importance=2), 1)
        self.assertEqual(a, b)
        self.assertEqual(self.db.val("SELECT count(*) FROM timeline_event"), 1)
        self.assertEqual(self.db.val("SELECT count(*) FROM chunk WHERE kind='event'"), 1)

    def test_location_time_thread_distinguish_occurrences(self):
        ids = {add_event(self.db, self.pid, self.item, 1)}
        for k,v in [("location","河"),("story_time","暮"),("thread","支线")]:
            ids.add(add_event(self.db, self.pid, dict(self.item, **{k:v}), 1))
        self.assertEqual(len(ids),4)

    def test_scope_isolated_by_chapter_and_project(self):
        a = add_event(self.db, self.pid, self.item, 1)
        b = add_event(self.db, self.pid, self.item, 2)
        c = add_event(self.db, self.other, self.item, 1)
        self.assertEqual(len({a,b,c}),3)
