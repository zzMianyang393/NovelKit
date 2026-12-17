import json
from contextlib import closing
import subprocess
import sys
import unittest
from unittest.mock import Mock

from novelkit import deep_study as ds, study_client as sc, study_phase as sp, study_memory as sm
from novelkit.workflow import digest
from study_fixtures import audit
import test_deep_study as fixtures


class LifecycleTests(unittest.TestCase):
    setUp=fixtures.DeepStudyTests.setUp
    tearDown=fixtures.DeepStudyTests.tearDown
    response=fixtures.DeepStudyTests.response
    model=fixtures.DeepStudyTests.model

    def old_rows(self, n):
        # Original schema/data as written before the lifecycle migration.
        self.db.close()
        path=self.root/'legacy.db'
        import sqlite3
        previous=None
        with closing(sqlite3.connect(path)) as raw, raw:
            raw.execute("CREATE TABLE meta (id INTEGER PRIMARY KEY, plan_id TEXT NOT NULL)")
            raw.execute("CREATE TABLE study (unit INTEGER PRIMARY KEY, report TEXT NOT NULL, report_id TEXT NOT NULL, evaluator TEXT NOT NULL, input_chars INTEGER NOT NULL)")
            raw.execute("INSERT INTO meta VALUES (1,?)",(self.m['plan_id'],))
            for i in range(1,n+1):
                p=ds.packet(self.m,self.text,i,previous)
                previous=self.response(p)
                if i==2:previous['summary']='这句错误记忆会污染后续'
                chars=len(ds.system_for(p))+len(json.dumps(p,ensure_ascii=False))
                raw.execute("INSERT INTO study VALUES(?,?,?,?,?)",(i,json.dumps(previous,ensure_ascii=False),digest(previous),'legacy mock fixture',chars))
        self.db=ds.connect(path,self.m)
        return path

    def test_candidate_and_exact_quotes_cannot_bypass_semantic_review(self):
        x=ds.next_unit(self.db,self.m,self.text)
        original=ds.write_unit(self.db,self.m,self.text,x,self.response(x['packet']),evaluator='author')
        history=[]
        self.assertEqual(ds.prefix(self.db,self.m,self.text,history=history)[0],0)
        self.assertEqual(history,[])
        x=ds.next_unit(self.db,self.m,self.text)
        self.assertEqual(x['candidate']['id'],original)
        self.assertEqual(ds.write_unit(self.db,self.m,self.text,x,audit(x['request']['payload'],'after_cutoff'),evaluator='reviewer'),'revise')
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],0)
        x=ds.next_unit(self.db,self.m,self.text)
        self.assertEqual(x['packet']['candidate_repairs'][0]['repair'],'只写当下动作')
        new=ds.write_unit(self.db,self.m,self.text,x,self.response(x['packet']),evaluator='author')
        self.assertNotEqual(original,new)
        x=ds.next_unit(self.db,self.m,self.text)
        self.assertEqual(ds.write_unit(self.db,self.m,self.text,x,audit(x['request']['payload'],'creative'),evaluator='reviewer'),'revise')
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],0)
        ds.advance(self.db,self.m,self.text,self.model(),evaluator='local fixture',max_units=1)
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],1)
        versions=ds.life.history(self.db,1)['versions']
        self.assertEqual([v['decision'] for v in versions],['revise','revise','pass'])
        self.assertEqual([v['active'] for v in versions],[False,False,True])

    def test_legacy_history_dependency_invalidation_keeps_originals(self):
        path=self.old_rows(4); hist=[]
        old=self.db.execute("SELECT * FROM study ORDER BY unit").fetchall()
        self.assertEqual(ds.prefix(self.db,self.m,self.text,history=hist)[0],4)
        self.assertEqual(ds.life.status(self.db)['legacy_unreviewed_units'],4)
        mp=Mock()
        mp.json.side_effect=lambda s,u,**k:dict(basis=json.loads(u)['basis'],boundary='open',summary='原阶段',updates=[])
        sp.advance(self.db,self.m,hist,mp,'legacy',every=2);sp.advance(self.db,self.m,hist,mp,'legacy',every=2)
        ms=Mock()
        ms.json.side_effect=lambda s,u,**k:dict(basis=json.loads(u)['basis'],boundary='open',summary='原合成',questions=[],relations=[])
        sm.synthesize(self.db,self.m,hist,1,3,ms,'legacy')
        stale=ds.next_unit(self.db,self.m,self.text)
        self.assertEqual(ds.quarantine(self.db,self.m,self.text,2,'合成场景：错把推测当成结果')['queued_units'],3)
        self.assertEqual(self.db.execute("SELECT * FROM study ORDER BY unit").fetchall(),old)
        self.assertEqual(ds.life.history(self.db,2)['legacy']['status'],'quarantined')
        newhist=[];mem=sm.Memory()
        self.assertEqual(ds.prefix(self.db,self.m,self.text,history=newhist,memory=mem)[0],1)
        self.assertNotIn('错误记忆',json.dumps(mem.entries,ensure_ascii=False))
        self.assertEqual(sp.replay(self.db,self.m,newhist,2),(0,{}))
        self.assertEqual(self.db.execute("SELECT kind,COUNT(*) FROM study_derived_archive GROUP BY kind").fetchall(),
                         [('phase_review',2),('synthesis',1)])
        with self.assertRaises(ValueError):
            sm.synthesize(self.db,self.m,hist,1,3,ms,'stale')
        with self.assertRaises(ValueError):
            ds.write_unit(self.db,self.m,self.text,stale,self.response(stale['packet']),evaluator='old')
        x=ds.next_unit(self.db,self.m,self.text)
        self.assertEqual(x['task'],'rebuild')
        ds.write_unit(self.db,self.m,self.text,x,evaluator='operator')
        x=ds.next_unit(self.db,self.m,self.text)
        self.assertIn('错误记忆',x['candidate']['report']['summary'])
        self.assertNotIn('memory',x['request']['payload'])
        ds.write_unit(self.db,self.m,self.text,x,audit(x['request']['payload'],'contradicted'),evaluator='reviewer')
        ds.advance(self.db,self.m,self.text,self.model(),evaluator='synthetic',max_units=3)
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],4)
        self.assertEqual(ds.life.status(self.db)['rebuild_queue_units'],0)
        self.assertEqual(ds.life.history(self.db,3)['versions'][0]['origin'],'rebuild')
        self.assertEqual(self.db.execute("SELECT * FROM study ORDER BY unit").fetchall(),old)
        with closing(ds.connect(path,self.m)) as resumed:
            self.assertEqual(ds.prefix(resumed,self.m,self.text)[0],4)

    def test_stale_binary_cannot_append_to_frozen_legacy_table(self):
        import sqlite3
        path=self.old_rows(2)
        with closing(sqlite3.connect(path)) as old:
            with self.assertRaises(sqlite3.IntegrityError):
                old.execute("INSERT INTO study SELECT 3,report,report_id,evaluator,input_chars FROM study WHERE unit=2")
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],2)

    def test_phase_and_synthesis_in_prefix_survive_later_repair(self):
        self.old_rows(4)
        h=[];ds.prefix(self.db,self.m,self.text,history=h)
        model=Mock()
        model.json.side_effect=lambda s,u,**k:dict(basis=json.loads(u)['basis'],boundary='open',summary='第一阶段',updates=[])
        sp.advance(self.db,self.m,h,model,'old',every=2)
        before=self.db.execute('SELECT * FROM phase_review').fetchall()
        ds.quarantine(self.db,self.m,self.text,3,'后面的报告过期')
        self.assertEqual(self.db.execute('SELECT * FROM phase_review').fetchall(),before)
        self.assertEqual(sp.replay(self.db,self.m,h[:2],2)[0],2)

    def test_workbuddy_protocol_rejects_stale_request_and_counts_only_promoted(self):
        path=self.old_rows(2)
        from novelkit.external import write_json
        plan=self.root/'plan.json';write_json(plan,self.m)
        job=dict(work=self.m['work'],file=self.path,plan=plan,db=path)
        before=sc.next_task(job,'declared source',every=4)
        ds.quarantine(self.db,self.m,self.text,2,'合成回归伤及后续')
        with self.assertRaises(ValueError):
            sc.submit(job,'declared source',before['request']['request_id'],self.response(before['request']['payload']),4)
        start=sc.next_task(job,'declared source',every=4)
        self.assertEqual(start['request']['task'],'study_rebuild')
        self.assertEqual(sc.submit(job,'declared source',start['request']['request_id'],{},4)['new_units'],0)
        q=sc.next_task(job,'declared review',every=4)
        self.assertNotEqual(q['request']['request_id'],q['request']['payload']['request_id'])
        self.assertEqual(sc.submit(job,'declared review',q['request']['request_id'],audit(q['request']['payload']),4)['new_units'],1)

    def test_cli_quarantine_and_history(self):
        path=self.old_rows(2)
        from novelkit.external import write_json
        plan=self.root/'plan.json';write_json(plan,self.m)
        def run(action,*args):
            p=subprocess.run([sys.executable,'-m','novelkit.deep_study',action,str(self.path),str(plan),
                              '--db',str(path),*args],capture_output=True,text=True,check=True)
            return json.loads(p.stdout)
        self.assertEqual(run('quarantine','--unit','2','--reason','旧稿发现事实错误')['status'],'quarantined')
        h=run('history','--unit','2')
        self.assertEqual(h['legacy']['status'],'quarantined')
        self.assertEqual(h['invalidations'][0]['from_unit'],2)
