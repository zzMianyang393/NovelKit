"""Scoped optional craft cases and explicit candidate import."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import craft_memory as cm, pipeline
from novelkit.craft_scope import import_candidate
from novelkit.config import load_config
from novelkit.db import DB
from test_creative_v2 import Model


class CraftScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.db = DB(self.path / 'test.db')
        self.pid = self.db.create_project('book', '测试', genre='玄幻')
        self.other = self.db.create_project('other', '另一本')
        self.case = dict(situation='战斗胜利后的奖励', weak='强制制造困难', preferred='展示奖励实际用途', reason='候选观察', tags=['奖励'],
                         scope=dict(genres=['玄幻'], triggers=['奖励'], exclude=['葬礼']), applicable_when='获得奖励之后', limitations_and_counterexamples='高潮余韵不一定需要额外篇幅')
        self.row = dict(id='K16', category='爽感', claim='展示奖励实际用途', applicable_when='获得奖励之后', evidence='私有原文不注入',
                        limitations_and_counterexamples='允许直接切换场景', evidence_level='候选，局部对照', status='candidate', mandatory=False)
        self.file = self.path / 'pack.jsonl'
        self.file.write_text(json.dumps(self.row, ensure_ascii=False), encoding='utf-8')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def add(self):
        cid = cm.add(self.db, self.pid, 'lesson', self.case, 'test')
        cm.decide(self.db, self.pid, cid, 'approved')
        return cid

    def import_one(self, triggers=('奖励',)):
        return import_candidate(self.db, self.pid, self.file, 'research-test', 'K16', triggers, genres=['玄幻'])

    def test_scope_requires_genre_and_trigger_and_excludes(self):
        cid = self.add()
        for genre, situation in [('都市','奖励'),('玄幻','修炼'),('玄幻','葬礼奖励'),('','奖励')]:
            self.assertEqual(cm.retrieve(self.db, self.pid, 1, '奖励玄幻', genre=genre, situation=situation), [])
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, '奖励', genre='玄幻', situation='领取奖励')[0]['id'], cid)
        self.assertEqual(cm.retrieve(self.db, self.other, 1, '奖励', genre='玄幻'), [])

    def test_candidate_import_is_pending_idempotent_and_no_raw_evidence(self):
        cid = self.import_one()
        self.assertEqual(self.import_one(), cid)
        self.assertEqual(cm.list_cases(self.db, self.pid)[0]['status'], 'pending')
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, '奖励', genre='玄幻'), [])
        cm.decide(self.db, self.pid, cid, 'approved')
        hit, = cm.retrieve(self.db, self.pid, 1, '奖励', genre='玄幻')
        self.assertEqual(hit['research_ref'], 'research-test:K16')
        self.assertEqual(hit['limitations_and_counterexamples'], '允许直接切换场景')
        self.assertNotIn('私有原文', cm.render([hit]))
        cm.decide(self.db, self.pid, cid, 'retired')
        self.assertEqual(self.import_one(), cid)
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, '奖励', genre='玄幻'), [])

    def test_invalid_research_and_scope_rejected(self):
        with self.assertRaises(ValueError):
            self.import_one(())
        self.file.write_text(json.dumps(dict(self.row, mandatory=True)), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.import_one()
        for scope in ({'unknown':['x']}, {'triggers':'奖励'}, {'genres':['']}):
            with self.assertRaises(ValueError):
                cm.add(self.db, self.pid, 'lesson', dict(self.case, scope=scope), 'test')
        self.assertEqual(cm.list_cases(self.db, self.pid), [])

    def test_budget_includes_counterexample_and_scope(self):
        self.add()
        hits = cm.retrieve(self.db, self.pid, 1, '奖励', genre='玄幻')
        cost = len(json.dumps(hits, ensure_ascii=False))
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, '奖励', genre='玄幻', budget=cost), hits)
        self.assertEqual(cm.retrieve(self.db, self.pid, 1, '奖励', genre='玄幻', budget=cost-1), [])
        self.assertIn('可全部不用', cm.render(hits))

    def test_pipeline_only_injects_applicable_approved_case(self):
        cid = self.add()
        self.db.ex('INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,?,\'planned\',?)', (self.pid, '奖励', '{"goal":"领取奖励"}'))
        self.db.commit()
        cfg = load_config()
        cfg['writing'].update(creative_v2=True, save_chapter_files=False)
        model = Model()
        with patch.object(model, 'json', wraps=model.json) as plan, patch.object(model, 'text', wraps=model.text) as write, patch('novelkit.creative.scorer.score_chapter', return_value={'passed':True,'vetoes':[]}), patch('novelkit.pipeline._run_extract_for_saved', return_value=({}, '')):
            pipeline.run_chapter(self.db, self.pid, dict(self.db.project('book')), cfg, model, 1, stream=False)
        self.assertIn(self.case['preferred'], plan.call_args_list[0].args[1])
        self.assertIn(self.case['limitations_and_counterexamples'], write.call_args_list[0].args[1])
        self.assertTrue(any(cid in json.loads(r['detail']).get('craft_ids', []) for r in self.db.q("SELECT detail FROM run_log WHERE action='creative_v2'")))
