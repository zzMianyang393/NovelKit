from study_fixtures import audit
import json
import unittest
from unittest.mock import Mock
from novelkit import deep_study as ds, study_memory as sm
import test_deep_study as fixtures


class MemoryTests(unittest.TestCase):
    setUp=fixtures.DeepStudyTests.setUp
    tearDown=fixtures.DeepStudyTests.tearDown
    response=fixtures.DeepStudyTests.response
    model=fixtures.DeepStudyTests.model
    def test_recall_old_prefix_and_resume(self):
        m=self.model();ds.advance(self.db,self.m,self.text,m,evaluator='test',max_units=2)
        ds.advance(self.db,self.m,self.text,m,evaluator='test',max_units=1,memory_v2=True)
        p=json.loads(m.json.call_args_list[-2].args[1]);self.assertTrue(p['memory'])
        self.assertTrue(all(x['unit']==1 for x in p['memory']))
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],3)
        self.db.execute('UPDATE study_candidate SET recall=0 WHERE unit=3');self.db.commit()
        with self.assertRaises(ValueError):ds.prefix(self.db,self.m,self.text)

    def test_recall_budget_and_no_future(self):
        m=sm.Memory()
        for i in (1,2,3):m.add(i,self.response(ds.packet(self.m,self.text,i,None)))
        self.assertTrue(m.retrieve('人物决定承担代价',2))
        self.assertTrue(all(x['unit']==1 for x in m.retrieve('人物决定承担代价',2)))
        self.assertEqual(m.retrieve('人物决定承担代价',2,budget=0),[])
        self.assertEqual(m.retrieve('zzzzzzz',4),[])

    def test_synthesis_requires_cross_unit_sources_and_is_idempotent(self):
        ds.advance(self.db,self.m,self.text,self.model(),evaluator='test',max_units=2)
        history=[];ds.prefix(self.db,self.m,self.text,history=history)
        p=sm.synth_payload(self.m,history,1,2)
        r=dict(basis=p['basis'],boundary='open',summary='前后行为',relations=[dict(claim='重复选择',conditions='相同任务',limitation='仅局部',refs=[dict(unit=1,observation=1),dict(unit=2,observation=1)])],questions=[])
        model=Mock();model.json.return_value=r
        self.assertEqual(sm.synthesize(self.db,self.m,history,1,2,model,'test'),r)
        self.assertEqual(sm.synthesize(self.db,self.m,history,1,2,model,'test'),r)
        self.assertEqual(model.json.call_count,1)
        bad=dict(r,relations=[dict(r['relations'][0],refs=[dict(unit=1,observation=1),dict(unit=1,observation=1)])])
        with self.assertRaises(ValueError):sm.validate_synthesis(bad,p)
        with self.assertRaises(ValueError):sm.synth_payload(self.m,history,1,3)
