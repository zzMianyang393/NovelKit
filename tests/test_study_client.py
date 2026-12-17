from study_fixtures import audit
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from novelkit import deep_study as ds, study_client as sc, study_supervisor as ss
from novelkit.external import write_json


class StudyClientTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.source=self.root/'book.txt';self.source.write_text(('人物决定承担代价。'*180+'\n')*4,encoding='utf-8')
        self.plan,self.text=ds.prepare(self.source,'书','作者',max_chars=1000,rights='authorized_for_analysis')
        write_json(self.root/'plan.json',self.plan);self.manifest=self.root/'jobs.json'
        write_json(self.manifest,[dict(work='书',file='book.txt',plan='plan.json',db='study.db')]);self.job=ss.jobs(self.manifest)[0]

    def tearDown(self):self.tmp.cleanup()

    def response(self,r):
        p=r['request']['payload']
        if r['request']['task']=='study_quality_review':return audit(p)
        if r['request']['task']=='study_phase':return dict(basis=p['basis'],boundary='open',summary='情节未闭合',updates=[])
        return dict(basis=p['basis'],kind='fiction',summary='人物行为',function='呈现选择',observations=[dict(dimension='character',observation='承担后果',conditions='存在选择',limitation='仅局部',evidence='人物决定承担代价')],open_questions=[])

    def commit(self,session,model):
        r=session.next('书',model);return session.submit('书',model,r['request']['request_id'],self.response(r))

    def test_model_switch_and_phase_without_changing_writing(self):
        session=sc.Session([self.job],every=2)
        self.assertEqual(self.commit(session,'Hy4 Flash')['status'],'candidate_saved')
        self.assertEqual(self.commit(session,'WorkBuddy-Synthetic-Reviewer')['new_units'],1)
        self.assertEqual(self.commit(session,'DeepSeek')['new_units'],0)
        self.assertEqual(self.commit(session,'Independent-Synthetic-Reviewer')['new_units'],1)
        phase=self.commit(session,'GLM')
        self.assertEqual(phase['new_phases'],1)
        self.assertEqual(phase['progress']['phase_cursor'],2)
        self.assertEqual(session.status()['completed_units'],2)
        self.assertEqual(session.next('书','Hy4 Flash')['request']['payload']['unit']['unit'],3)
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.job['db'])) as db:
            self.assertEqual([x[0] for x in db.execute('SELECT author FROM study_candidate ORDER BY unit')],['WorkBuddy/Hy4 Flash (declared)','WorkBuddy/DeepSeek (declared)'])

    def test_invalid_evidence_wrong_model_and_stale_request(self):
        s=sc.Session([self.job],every=2);r=s.next('书','Hy4 Flash');rid=r['request']['request_id'];bad=self.response(r);bad['observations'][0]['evidence']='不存在的原文'
        with self.assertRaises(ValueError):s.submit('书','Hy4 Flash',rid,bad)
        with self.assertRaises(ValueError):s.submit('书','Other',rid,self.response(r))
        self.assertEqual(s.status()['completed_units'],0)
        self.assertEqual(s.submit('书','Hy4 Flash',rid,self.response(r))['new_units'],0)
        with self.assertRaises(ValueError):s.submit('书','Hy4 Flash',rid,self.response(r))
        with self.assertRaises(ValueError):sc.submit(self.job,'Hy4 Flash',rid,self.response(r),2)

    def test_declared_client_is_bound_and_separate_from_model_label(self):
        workbuddy=sc.next_task(self.job,'Same model')
        dot=sc.next_task(self.job,'Same model',client_name='Dot')
        self.assertEqual(dot['request']['client'],'Dot')
        self.assertNotEqual(workbuddy['request']['request_id'],dot['request']['request_id'])
        with self.assertRaises(ValueError):
            sc.submit(self.job,'Same model',dot['request']['request_id'],self.response(dot))
        sc.submit(self.job,'Same model',dot['request']['request_id'],self.response(dot),client_name='Dot')
        with sc.opened(self.job) as (db,_,_):
            self.assertEqual(db.execute('SELECT author FROM study_candidate').fetchone()[0],'Dot/Same model (declared)')

    def test_scope_and_session_budget(self):
        s=sc.Session([self.job],every=2,max_tasks=1)
        with self.assertRaises(ValueError):s.next('其他书','Hy4 Flash')
        a=s.next('书','Hy4 Flash');b=s.next('书','Hy4 Flash');self.assertEqual(a,b)
        self.assertEqual(s.next('书','Other')['status'],'paused_session_budget')
        s.submit('书','Hy4 Flash',a['request']['request_id'],self.response(a))
        self.assertEqual(s.next('书','Hy4 Flash')['status'],'paused_session_budget')
        self.assertEqual(sc.Session([self.job],every=2,max_chars=1).next('书','Hy4 Flash')['status'],'paused_session_budget')

    def test_stdio_round_trip(self):
        msgs=[dict(jsonrpc='2.0',id=1,method='initialize',params={'protocolVersion':'2025-03-26'}),dict(jsonrpc='2.0',method='notifications/initialized'),dict(jsonrpc='2.0',id=2,method='tools/list'),dict(jsonrpc='2.0',id=3,method='tools/call',params=dict(name='study_next',arguments=dict(book='书',model='Hy4 Flash')))]
        p=subprocess.run([sys.executable,'-m','novelkit.study_client',str(self.manifest),'--phase-every','2','mcp'],input=''.join(json.dumps(x)+'\n' for x in msgs).encode(),capture_output=True,timeout=20)
        self.assertEqual(p.returncode,0,p.stderr);r=[json.loads(line) for line in p.stdout.splitlines()];self.assertEqual([x['id'] for x in r],[1,2,3]);self.assertEqual(len(r[1]['result']['tools']),3)
        self.assertEqual(json.loads(r[2]['result']['content'][0]['text'])['request']['task'],'deep_study')
