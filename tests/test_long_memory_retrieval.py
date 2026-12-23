"""Long-distance retrieval and historical ranking regressions on synthetic data."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from novelkit import cli, story_state as ss
from novelkit.context import build_context
from novelkit.db import DB
from novelkit.knowledge import plant_foreshadow, resolve_foreshadow, touch_foreshadow
from novelkit.memory import drop_chunk, index_chunk, reindex_all, search


class LongMemoryRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / 'test.db')
        self.pid = self.db.create_project('fixture', '测试')
        self.other = self.db.create_project('other', '另一本')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_future_clue_crowding_and_missing_index(self):
        # The true historical clue need not exist in the latest FTS index.
        code = plant_foreshadow(self.db, self.pid, {'title': '旧约', 'detail': '铜铃借约'}, 1)
        touch_foreshadow(self.db, self.pid, code, '', '北海暗门', 600)
        for i in range(220):
            self.db.ex('INSERT INTO foreshadow(project_id,code,title,detail,planted_chapter,clues) VALUES(?,?,?,?,?,?)',
                       (self.pid, f'F{i}', '其他事', '其他事', 2, json.dumps([{'ch':600,'text':'铜铃借约'*10}],ensure_ascii=False)))
        reindex_all(self.db, self.pid)
        hits = search(self.db, self.pid, '铜铃借约', kinds=['foreshadow'], before_chapter=500)
        self.assertEqual(len(hits), 1)
        self.assertIn('旧约', hits[0]['label'])
        self.assertNotIn('北海暗门', hits[0]['text'])
        self.assertEqual(hits[0]['status'], 'open')
        drop_chunk(self.db, self.pid, 'foreshadow', hits[0]['ref_id'])
        self.assertEqual(search(self.db, self.pid, '铜铃借约', kinds=['foreshadow'], before_chapter=500), hits)

    def test_historical_ranking_unchanged_by_future_or_other_project(self):
        index_chunk(self.db, self.pid, 'chapter', 1, '过去一', '铜铃借约', 20)
        index_chunk(self.db, self.pid, 'chapter', 2, '过去二', '铜铃外观', 21)
        before = search(self.db, self.pid, '铜铃借约', before_chapter=500)
        for i in range(250):
            index_chunk(self.db, self.pid, 'chapter', i+1000, '未来', '铜铃借约'*10, 501+i)
            index_chunk(self.db, self.other, 'chapter', i+1000, '别书', '铜铃借约'*10, 1)
        self.assertEqual(search(self.db, self.pid, '铜铃借约', before_chapter=500), before)
        self.assertEqual(before[0]['chapter_no'], 20)
        self.assertEqual(search(self.db, self.pid, '铜铃借约', before_chapter=500, k=0), [])

    def test_resolved_is_evidence_not_active_thread(self):
        code = plant_foreshadow(self.db, self.pid, {'title':'铜铃借约','detail':'借出铜铃'}, 1)
        resolve_foreshadow(self.db, self.pid, code, '', '归还铜铃', 5)
        self.assertEqual(search(self.db, self.pid, '铜铃', before_chapter=5)[0]['status'], 'open')
        self.assertEqual(search(self.db, self.pid, '铜铃', before_chapter=6)[0]['status'], 'resolved')
        self.db.ex('INSERT INTO chapter(project_id,no,outline) VALUES(?,?,?)', (self.pid, 6, json.dumps({'foreshadow_payoff':[code]})))
        ctx = build_context(self.db, self.pid, 6, {})
        self.assertNotIn('铜铃借约', ctx['sections']['foreshadow'])

    def test_requested_open_thread_survives_crowded_ledger(self):
        for i in range(15):
            plant_foreshadow(self.db, self.pid, {'title':f'无关线索{i}','importance':5}, 1)
        code = plant_foreshadow(self.db, self.pid, {'title':'低优先旧约','importance':1}, 20)
        self.db.ex('INSERT INTO chapter(project_id,no,outline) VALUES(?,?,?)', (self.pid, 500, json.dumps({'foreshadow_payoff':[code]})))
        text = build_context(self.db, self.pid, 500, {})['sections']['foreshadow']
        self.assertTrue(text.startswith(f'- {code}《低优先旧约》'))
        self.assertIn('★ 本章必须推进或回收', text)

    def test_history_reserves_distinct_chapters(self):
        for i in range(100):
            index_chunk(self.db, self.pid, 'chapter', i+100, f'重复片段{i}', '铜铃借约', 20)
        index_chunk(self.db, self.pid, 'summary', 2, '第二历史', '铜铃借约', 30)
        self.db.ex('INSERT INTO chapter(project_id,no,outline) VALUES(?,?,?)', (self.pid, 500, json.dumps({'goal':'铜铃借约'},ensure_ascii=False)))
        ctx = build_context(self.db, self.pid, 500, {'writing':{'retrieve_k':4}})
        self.assertIn('第二历史', ctx['sections']['history'])
        self.assertLessEqual(ctx['sections']['history'].count('重复片段'), 3)

    def test_old_event_and_causal_anchor_retrieved_under_budget(self):
        events = [dict(id='1:1',description='老人送给少年一枚古钱',causes=[],evidence='原文'),
                  dict(id='20:1',description='北海铜铃借约',causes=['1:1'],evidence='原文')]
        events += [dict(id=f'{ch}:1',description='日常修行' * 20,causes=[],evidence='原文') for ch in range(21,500)]
        state = {'events':events, 'beliefs':[]}
        with patch.object(ss, 'history', return_value=state):
            result = ss.context(None, self.pid, 500, {'goal':'北海铜铃借约'}, 550)
        ids = [e['id'] for e in result['events']]
        self.assertEqual(ids[0], '20:1')
        self.assertIn('1:1', ids)
        self.assertIn('499:1', ids)
        self.assertLessEqual(len(json.dumps(result,ensure_ascii=False)),550)
        self.assertTrue(all('evidence' not in e for e in result['events']))

    def test_cli_historical_miss_does_not_fall_back_to_future(self):
        index_chunk(self.db, self.pid, 'chapter', 100, '未来', '北海暗门', 600)
        with patch.object(cli, '_ctx', return_value=({}, self.db, self.pid, None, None)):
            output = io.StringIO()
            with redirect_stdout(output):
                cli.cmd_search(SimpleNamespace(query='北海暗门', limit=8, before=500))
            self.assertIn('没有找到', output.getvalue())
            output = io.StringIO()
            with redirect_stdout(output):
                cli.cmd_search(SimpleNamespace(query='北海暗门', limit=8, before=0))
            self.assertIn('未来', output.getvalue())

    def test_anchor_not_in_valid_projection_cannot_be_reintroduced(self):
        state = {'events':[dict(id='20:1',description='铜铃借约',causes=['1:1'],evidence='原文')], 'beliefs':[]}
        with patch.object(ss, 'history', return_value=state):
            result = ss.context(None,self.pid,500,{'goal':'铜铃借约'},500)
        self.assertEqual([e['id'] for e in result['events']], ['20:1'])


if __name__ == '__main__':
    unittest.main()
