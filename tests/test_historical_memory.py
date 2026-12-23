"""Historical-memory regression fixtures, never using a manuscript database."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from novelkit.context import _profile
from novelkit.db import DB
from novelkit.knowledge import (add_relation, open_foreshadows, plant_foreshadow,
                                relations_before, resolve_foreshadow, revert_chapter,
                                touch_foreshadow)
from novelkit.memory import reindex_all, search


class HistoricalMemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'fixture.db'
        self.db = DB(self.path)
        self.pid = self.db.ex("INSERT INTO project(slug,title) VALUES('fixture','测试')")
        self.a = self.db.ex("INSERT INTO character(project_id,name,first_chapter) VALUES(?,?,1)", (self.pid, '甲'))
        self.b = self.db.ex("INSERT INTO character(project_id,name,first_chapter) VALUES(?,?,1)", (self.pid, '乙'))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def plant(self):
        return plant_foreshadow(self.db, self.pid, {'title': '铜铃借约', 'detail': '借出铜铃'}, 1)

    def test_future_payoff_does_not_hide_open_foreshadow(self):
        code = self.plant()
        resolve_foreshadow(self.db, self.pid, code, '', '归还铜铃', 5)
        for no in (2, 5):
            row, = open_foreshadows(self.db, self.pid, no)
            self.assertEqual(row['status'], 'open')
            self.assertEqual(row['payoff_chapter'], 0)
            self.assertEqual(row['payoff_note'], '')
        self.assertEqual(open_foreshadows(self.db, self.pid, 6), [])
        self.assertEqual(open_foreshadows(self.db, self.pid), [])
        self.assertEqual(self.db.val('SELECT status FROM foreshadow'), 'resolved')

    def test_future_clues_and_same_chapter_are_excluded(self):
        code = self.plant()
        touch_foreshadow(self.db, self.pid, code, '', '北海暗门', 6)
        self.assertEqual(open_foreshadows(self.db, self.pid, 1), [])
        row, = open_foreshadows(self.db, self.pid, 6)
        self.assertEqual(row['status'], 'open')
        self.assertNotIn('北海暗门', row['clues'])
        row, = open_foreshadows(self.db, self.pid, 7)
        self.assertEqual(row['status'], 'reinforced')
        self.assertIn('北海暗门', row['clues'])

    def test_historical_search_does_not_return_future_clue_text(self):
        code = self.plant()
        touch_foreshadow(self.db, self.pid, code, '', '北海暗门', 6)
        reindex_all(self.db, self.pid)
        self.assertEqual(search(self.db, self.pid, '北海暗门', kinds=['foreshadow'], before_chapter=6), [])
        hit, = search(self.db, self.pid, '铜铃', kinds=['foreshadow'], before_chapter=6)
        self.assertNotIn('北海暗门', hit['text'])
        hit, = search(self.db, self.pid, '北海暗门', kinds=['foreshadow'], before_chapter=7)
        self.assertIn('北海暗门', hit['text'])

    def relation(self, chapter, kind, note=''):
        add_relation(self.db, self.pid, '甲', '乙', kind, 5, note, chapter)

    def test_relation_history_profile_and_replay(self):
        self.relation(1, '同门', '初识')
        self.relation(6, '仇敌', '决裂')
        self.relation(1, '同门', '初识')
        self.assertEqual(self.db.val('SELECT COUNT(*) FROM relation_history'), 2)
        self.assertEqual(self.db.val('SELECT kind FROM relation'), '仇敌')
        row = self.db.one('SELECT * FROM character WHERE id=?', (self.a,))
        self.assertIn('同门', _profile(self.db, self.pid, row, 2))
        self.assertNotIn('仇敌', _profile(self.db, self.pid, row, 6))
        self.assertIn('仇敌', _profile(self.db, self.pid, row, 7))
        self.assertEqual(relations_before(self.db, self.pid, self.a, 1), [])

    def test_out_of_order_and_revert_relation(self):
        self.relation(6, '仇敌', '未来')
        self.relation(1, '同门')
        self.assertEqual(relations_before(self.db, self.pid, self.a, 2)[0]['note'], '')
        self.assertEqual(self.db.val('SELECT kind FROM relation'), '仇敌')
        revert_chapter(self.db, self.pid, 6)
        self.assertEqual(self.db.val('SELECT kind FROM relation'), '同门')
        revert_chapter(self.db, self.pid, 1)
        self.assertEqual(self.db.val('SELECT COUNT(*) FROM relation'), 0)

    def test_v4_migration_does_not_invent_lost_history(self):
        self.db.close()
        conn = sqlite3.connect(self.path)
        conn.execute('DROP TABLE relation_history')
        conn.execute('PRAGMA user_version=4')
        conn.execute('INSERT INTO relation(project_id,a_id,b_id,kind,chapter_no) VALUES(?,?,?,?,?)',
                     (self.pid, self.a, self.b, '仇敌', 6))
        conn.commit()
        conn.close()
        self.db = DB(self.path)
        self.assertEqual(self.db.user_version, 5)
        self.assertEqual(relations_before(self.db, self.pid, self.a, 2), [])
        self.assertEqual(relations_before(self.db, self.pid, self.a, 7)[0]['kind'], '仇敌')
        self.db.close()
        self.db = DB(self.path)
        self.assertEqual(self.db.val('SELECT COUNT(*) FROM relation_history'), 1)

    def test_project_cleanup_includes_history_and_is_isolated(self):
        from novelkit.safety import plan_clean_project, apply_clean_project
        self.relation(1, '同门')
        other = self.db.ex("INSERT INTO project(slug,title) VALUES('other','另一本')")
        for name in ('甲', '乙'):
            self.db.ex("INSERT INTO character(project_id,name,first_chapter) VALUES(?,?,1)", (other, name))
        add_relation(self.db, other, '甲', '乙', '师徒', 5, '', 1)
        self.db.commit()
        plan = plan_clean_project(self.path, 'fixture', with_files=False)
        self.assertEqual(plan['rows']['relation_history'], 1)
        apply_clean_project(self.path, plan)
        self.assertEqual(self.db.val('SELECT COUNT(*) FROM relation_history WHERE project_id=?', (self.pid,)), 0)
        self.assertEqual(self.db.val('SELECT COUNT(*) FROM relation_history WHERE project_id=?', (other,)), 1)


if __name__ == '__main__':
    unittest.main()
