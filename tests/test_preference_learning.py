import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from novelkit import preference_learning as pl, aesthetic_memory as am, craft_memory
from novelkit.db import DB
from novelkit.external import ExternalLLM, PendingExternal, write_json


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=DB(Path(self.tmp.name)/'test.db')
        self.pid=self.db.create_project('pref','偏好')
        self.p=pl.pair('scene','同一修炼任务','人物主动选路。'*30,'人物等待指点。'*30)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def vote(self,b,w):
        return dict(basis=b['basis'],winner=w,reason='比较实际行动',findings=[dict(label=k,evidence=t[:6],reason='动作证据') for k,t in b['samples'].items()])

    def lesson(self):
        return dict(pair_id=self.p['pair_id'],dimension='character',situation='修炼选择',weak='等待',preferred='主动选择',reason='展现能动性',conditions='具有选择空间',exceptions='无路可选',test='同目标的原创场景比较',tags=['修炼'],preferred_evidence=self.p['texts'][0][:6],weak_evidence=self.p['texts'][1][:6])

    def report(self):
        return pl.validate_report(self.p,dict(pair_id=self.p['pair_id'],evaluator='same-model',votes=[self.vote(pl.ballot(self.p,0),'A'),self.vote(pl.ballot(self.p,1),'B')],lesson=self.lesson()))

    def test_pair_order_invariant_and_tamper(self):
        self.assertEqual(pl.pair('scene',self.p['context'],*reversed(self.p['texts'])),self.p)
        with self.assertRaises(ValueError):
            pl.verify(dict(self.p,context='changed'))

    def test_position_bias_cannot_learn(self):
        votes=[self.vote(pl.ballot(self.p,i),'A') for i in (0,1)]
        r=pl.validate_report(self.p,dict(pair_id=self.p['pair_id'],evaluator='same-model',votes=votes,lesson=None))
        self.assertEqual(r['status'],'inconclusive')
        self.assertIsNone(am.queue(self.db,self.pid,self.p,r)['case_id'])
        with self.assertRaises(ValueError):
            pl.validate_report(self.p,dict(r,lesson=self.lesson()))

    def test_evidence_and_version_rejected(self):
        r=self.report()
        r['votes'][0]['findings'][0]['evidence']='虚构引文'
        with self.assertRaises(ValueError):
            pl.validate_report(self.p,r)
        r=self.report();r['lesson']['preferred_evidence']=self.p['texts'][1][:6]
        with self.assertRaises(ValueError):
            pl.validate_report(self.p,r)

    def test_pending_deduplicated_and_scope(self):
        r=self.report();first=am.queue(self.db,self.pid,self.p,r)
        self.assertEqual(first,am.queue(self.db,self.pid,self.p,r))
        self.assertEqual(len(am.list_records(self.db,self.pid)),1)
        self.assertEqual(craft_memory.retrieve(self.db,self.pid,1,'修炼'),[])
        case=craft_memory.list_cases(self.db,self.pid)[0]
        self.assertNotIn('preferred_evidence',case['data'])
        craft_memory.decide(self.db,self.pid,first['case_id'],'approved')
        self.assertTrue(craft_memory.retrieve(self.db,self.pid,1,'修炼'))
        self.assertEqual(am.list_records(self.db,self.pid)[0]['case_status'],'approved')
        other=self.db.create_project('other','其他')
        self.assertEqual(am.list_records(self.db,other),[])
        with self.assertRaises(ValueError):
            am.queue(self.db,self.pid,self.p,dict(r,evaluator='second-label'))

    def test_model_calls_and_no_lesson_on_disagreement(self):
        m=Mock();m.json.side_effect=lambda s,u,**kw:self.vote(json.loads(u),'A')
        r=pl.learn(m,self.p,'same-model')
        self.assertEqual(m.json.call_count,2)
        self.assertIsNone(r['lesson'])

    def test_external_resume_uses_exact_requests(self):
        llm=ExternalLLM(Path(self.tmp.name)/'exchange',['pref',self.p['pair_id']]);llm.chapter=1
        for i in (0,1):
            with self.assertRaises(PendingExternal) as c:
                pl.learn(llm,self.p,'same-model')
            req=json.loads(c.exception.request.read_text(encoding='utf-8'))
            self.assertEqual(req['task'],'preference_compare')
            write_json(c.exception.response,dict(request_id=req['request_id'],content=self.vote(pl.ballot(self.p,i),'A' if i==0 else 'B')))
        with self.assertRaises(PendingExternal) as c:
            pl.learn(llm,self.p,'same-model')
        req=json.loads(c.exception.request.read_text(encoding='utf-8'))
        self.assertEqual(req['task'],'preference_distill')
        write_json(c.exception.response,dict(request_id=req['request_id'],content=self.lesson()))
        self.assertEqual(pl.learn(llm,self.p,'same-model')['status'],'provisional')
