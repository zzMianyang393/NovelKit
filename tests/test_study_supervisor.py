from study_fixtures import audit
import json
from contextlib import closing
from pathlib import Path
import tempfile
import sqlite3
import unittest
from unittest.mock import Mock, patch

from novelkit import deep_study as ds, study_supervisor as ss
from novelkit.external import ExternalLLM, write_json
from novelkit.llm import LLMError


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        self.manifest = self.root/'jobs.json'
        rows = []
        for name in ('甲', '乙'):
            source = self.root/(name+'.txt')
            source.write_text(('人物选择并承担代价。'*150+'\n')*3, encoding='utf-8')
            plan,_ = ds.prepare(source,name,'作者',max_chars=1000,rights='authorized_for_analysis')
            write_json(self.root/(name+'.json'),plan)
            rows.append(dict(work=name,file=source.name,plan=name+'.json',db=name+'.db'))
        write_json(self.manifest,rows)
        self.jobs=ss.jobs(self.manifest)

    def tearDown(self):
        self.tmp.cleanup()

    def answer(self,p):
        if 'factual_targets' in p:return audit(p)
        return dict(basis=p['basis'],kind='fiction',summary='人物选择',function='选择',observations=[dict(dimension='character',observation='承担代价',conditions='有选择',limitation='仅局部',evidence='人物选择并承担代价')],open_questions=[])

    def model(self,job,plan):
        m=Mock();m.json.side_effect=lambda s,u,**kw:self.answer(json.loads(u));return m

    def test_parallel_isolation_and_resume(self):
        r=ss.execute(self.jobs,self.model,max_units=1,workers=2)
        self.assertEqual(r['new_units'],2);self.assertEqual(r['allocated_units'],2)
        r=ss.execute(self.jobs,self.model,max_units=1,workers=2)
        self.assertEqual(r['completed_units'],4)
        self.assertEqual(ss.execute(self.jobs)['completed_units'],4)

    def test_failure_one_book_does_not_stop_other(self):
        def factory(job,plan):
            if job['work']=='甲':
                m=Mock();m.json.side_effect=LLMError('private error');return m
            return self.model(job,plan)
        r=ss.execute(self.jobs,factory,max_units=1,workers=2)
        self.assertEqual(r['status_counts'],{'blocked':1,'paused_budget':1})
        self.assertEqual(r['new_units'],1)
        self.assertNotIn('private error',json.dumps(r))

    def test_external_requests_and_resume(self):
        factory=lambda j,m:ExternalLLM(self.root/'exchange',['deep_study',m['plan_id'],'real'])
        for task in ('deep_study','study_quality_review'):
            r=ss.execute(self.jobs,factory,evaluator='real',max_units=1,workers=2)
            self.assertEqual(r['status_counts'],{'waiting':2});self.assertEqual(r['new_units'],0)
            for x in r['books']:
                req=json.loads(Path(x['request']).read_text(encoding='utf-8'))
                write_json(Path(x['response']),dict(request_id=req['request_id'],content=self.answer(json.loads(req['messages'][-1]['content']))))
        self.assertEqual(ss.execute(self.jobs,factory,evaluator='real',max_units=1,workers=2)['new_units'],2)

    def test_duplicate_paths_and_selection(self):
        self.assertEqual(len(ss.jobs(self.manifest,['甲'])),1)
        with self.assertRaises(ValueError):ss.jobs(self.manifest,['未知'])
        rows=json.loads(self.manifest.read_text());rows[1]['db']=rows[0]['db'];write_json(self.manifest,rows)
        with self.assertRaises(ValueError):ss.jobs(self.manifest)

    def test_budget_and_api_opt_in(self):
        self.assertEqual(ss.execute(self.jobs,self.model,max_chars=1)['new_units'],0)
        self.assertEqual(ss.main(['run',str(self.manifest),'--evaluator','test']),1)
        self.assertEqual(ss.main(['run',str(self.manifest),'--evaluator','test','--api']),1)

    def test_busy_book_isolated(self):
        with closing(sqlite3.connect(self.jobs[0]['db'].with_suffix('.study-lock.db'))) as lock:
            lock.execute('BEGIN EXCLUSIVE')
            r=ss.execute(self.jobs,self.model,max_units=1,workers=2)
        self.assertEqual(r['status_counts'],{'busy':1,'paused_budget':1})
        self.assertEqual(r['new_units'],1)

    def test_model_budget_respects_existing_lower_cap(self):
        cfg={'llm':{'max_api_attempts':2,'max_reported_tokens':0}}
        with patch.object(ss,'build_llm',return_value=Mock()) as build:
            llm=ss.api_factory(cfg,5,1000)(self.jobs[0],{})
        self.assertEqual(build.call_args.args[0]['llm'],{'max_api_attempts':2,'max_reported_tokens':1000})
        self.assertEqual(cfg['llm']['max_reported_tokens'],0)
        self.assertEqual(llm.usage_log,self.jobs[0]['db'].with_suffix('.usage.jsonl'))
