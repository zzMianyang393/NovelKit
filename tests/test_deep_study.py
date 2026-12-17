from study_fixtures import audit
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from novelkit import deep_study as ds
from novelkit.external import ExternalLLM,PendingExternal,write_json


class DeepStudyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.path=self.root/'book.txt'
        self.path.write_text('序章\n'+''.join(f'第{i}章 标题\n'+('人物决定承担代价。'*180)+'\n' for i in ('一','二','二','三')),encoding='utf-8')
        self.m,self.text=ds.prepare(self.path,'书','作者',rights='authorized_for_analysis',max_chars=1000)
        self.db=ds.connect(self.root/'study.db',self.m)

    def tearDown(self):
        self.db.close();self.tmp.cleanup()

    def response(self,p):
        q=p['body'][p['body'].index('人物决定'):][:8] if '人物决定' in p['body'] else p['body'].strip()[:8]
        return dict(basis=p['basis'],kind='fiction',summary='人物选择代价',function='呈现决策',observations=[dict(dimension='character',observation='作出选择',conditions='具备选择空间',limitation='不能推断整本书',evidence=q)],open_questions=['后果如何'])

    def model(self):
        m=Mock();m.json.side_effect=lambda s,u,**kw:audit(json.loads(u)) if kw["task"]=="study_quality_review" else self.response(json.loads(u));return m

    def test_no_gaps_even_with_bad_headings(self):
        self.assertEqual(''.join(self.text[u['start']:u['end']] for u in self.m['units']),self.text)
        self.assertTrue(all(0<u['end']-u['start']<=1000 for u in self.m['units']))
        self.assertEqual(ds.verified(self.path,self.m),self.text)

    def test_budget_and_resume_no_repeat(self):
        m=self.model();r=ds.advance(self.db,self.m,self.text,m,evaluator='test',max_input_chars=1)
        self.assertEqual(m.json.call_count,0);self.assertEqual(r['studied_chars'],0)
        r=ds.advance(self.db,self.m,self.text,m,evaluator='test',max_units=1)
        self.assertEqual(r['completed_units'],1);self.assertEqual(m.json.call_count,2)
        r=ds.advance(self.db,self.m,self.text,m,evaluator='test',max_units=100,max_input_chars=1000000)
        self.assertEqual(r['coverage'],100);self.assertEqual(m.json.call_count,2*len(self.m['units']))
        self.assertEqual(r['studied_chars'],len(self.text))

    def test_bad_evidence_does_not_advance(self):
        m=self.model();m.json.side_effect=lambda s,u,**kw:dict(self.response(json.loads(u)),observations=[])
        with self.assertRaises(ValueError):ds.advance(self.db,self.m,self.text,m,evaluator='test')
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],0)

    def test_version_and_corrupted_prefix(self):
        ds.advance(self.db,self.m,self.text,self.model(),evaluator='test',max_units=1)
        self.db.execute('UPDATE study_audit SET audit_id="bad"');self.db.commit()
        with self.assertRaises(ValueError):ds.prefix(self.db,self.m,self.text)
        self.path.write_text('修改正文',encoding='utf-8')
        with self.assertRaises(ValueError):ds.verified(self.path,self.m)
        changed,_=ds.prepare(self.path,'书','作者',rights='authorized_for_analysis')
        with self.assertRaises(ValueError):ds.connect(self.root/'study.db',changed)

    def test_external_bridge_and_chain(self):
        m=ExternalLLM(self.root/'exchange',['deep',self.m['plan_id']])
        for i in (1,2):
            for task in ('deep_study','study_quality_review'):
                with self.assertRaises(PendingExternal) as c:
                    ds.advance(self.db,self.m,self.text,m,evaluator='test',max_units=10)
                req=json.loads(c.exception.request.read_text(encoding='utf-8'));p=json.loads(req['messages'][-1]['content'])
                self.assertEqual(req['chapter'],i);self.assertEqual(req['task'],task)
                if task=='deep_study':
                    self.assertEqual(p['previous'] is None,i==1)
                write_json(c.exception.response,dict(request_id=req['request_id'],
                    content=self.response(p) if task=='deep_study' else audit(p)))
        r=ds.advance(self.db,self.m,self.text,m,evaluator='test',max_units=1)
        self.assertEqual(r['completed_units'],2)
