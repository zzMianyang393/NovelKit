"""Synthetic original trials; not evidence of literary quality."""
from contextlib import closing
import json
import unittest
from pathlib import Path

from novelkit import benchmark, craft_memory as cm, deep_study as ds, study_craft as bridge
from novelkit.db import DB, text_digest
from novelkit.external import write_json
import test_deep_study as fixtures


LESSON=dict(situation='遗言与当下选择',weak='解释局外发生的旧事',preferred='用留白鼓励下一次尝试',
            reason='不同场景也可辨别立即得益与隐藏代价；若读者不知道目标则不适用',tags=['选择','留白'])


class BridgeTests(unittest.TestCase):
    def setUp(self):
        fixtures.DeepStudyTests.setUp(self)
        # unittest runs cleanup callbacks in reverse order. Register the temp
        # directory first so Windows sees all SQLite handles closed before removal.
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.db.close)

    response=fixtures.DeepStudyTests.response
    model=fixtures.DeepStudyTests.model

    def project(self):
        plan=self.root/'study.json';write_json(plan,self.m)
        db=DB(self.root/'writing.db');self.addCleanup(db.close)
        pid=db.create_project('writer','测试作品',genre='原创')
        return db,pid,plan

    def propose(self, db,pid,plan,lesson=LESSON):
        return bridge.proposed_case(db,pid,self.path,plan,self.root/'study.db',1,1,lesson)['case_id']

    def active_case(self):
        db,pid,plan=self.project()
        ds.advance(self.db,self.m,self.text,self.model(),evaluator='fixture',max_units=1)
        return db,pid,self.propose(db,pid,plan)

    def test_prior_to_formal_invalid_then_pending_and_source_loss(self):
        db,pid,plan=self.project()
        with self.assertRaises(ValueError):self.propose(db,pid,plan)
        ds.advance(self.db,self.m,self.text,self.model(),evaluator='fixture',max_units=1)
        with self.assertRaises(ValueError):self.propose(db,pid,plan,dict(LESSON,evidence='原文'))
        cid=self.propose(db,pid,plan)
        self.assertEqual(cm.list_cases(db,pid)[0]['status'],'pending')
        with self.assertRaises(ValueError): cm.decide(db,pid,cid,'approved')
        a,b=self.root/'control.db',self.root/'treatment.db'
        bridge.trial_copies(db,pid,cid,a,b)
        with closing(DB(b,readonly=True)) as trial:
            self.assertEqual(cm.retrieve(trial,pid,1,'人物选择')[0]['id'],cid)
            ds.quarantine(self.db,self.m,self.text,1,'原研读证据失实')
            self.assertEqual(cm.retrieve(trial,pid,1,'人物选择'),[])

    def _fill_original(self, path,pid, text, case_ids):
        with closing(DB(path)) as db, db.transaction():
            db.ex("INSERT INTO chapter(project_id,no,title,text,status) VALUES(?,1,?,?,'saved')",(pid,'第一章',text))
            run='run-'+text_digest(text)
            db.log(pid,'creative_v2',json.dumps(dict(stage='planned',chapter=1,run_id=run,craft_ids=case_ids)))
            db.log(pid,'creative_v2',json.dumps(dict(stage='accepted',chapter=1,run_id=run,text_hash=text_digest(text))))

    def trial(self,db,pid,cid,i,*,gain):
        a,b=self.root/f'a{i}.db',self.root/f'b{i}.db'
        bridge.trial_copies(db,pid,cid,a,b)
        self._fill_original(a,pid,f'独立控制稿{i}，人物从窗边拾回一盏冷灯。',[])
        self._fill_original(b,pid,f'独立试验稿{i}，来访时攒下的疑问在门后的熄灯里慢慢浮明。',[cid])
        out=self.root/f'trial{i}'
        bridge.prepare_blind(db,pid,cid,a,b,'writer',1,1,out)
        key=json.loads((out/'private_key.json').read_text())
        vote=next(label for label,v in key['labels'].items() if v==('V2' if gain else 'V1'))
        paths=[]
        for num in range(2):
            rating=dict(id=key['id'],reviewer=f'合成评分人{num}',preference=vote,scores={
                label:{d:(8 if d!='read_on' or label==vote else 6) for d in benchmark.DIMENSIONS}
                for label in ('A','B')})
            path=out/f'synthetic{num}.json';write_json(path,rating);paths.append(path)
        return out,paths

    def test_two_positive_allow_manual_and_two_negative_retire(self):
        db,pid,cid=self.active_case()
        a,ar=self.trial(db,pid,cid,1,gain=True)
        with self.assertRaises(ValueError):bridge.record(db,pid,a,ar[:1])
        self.assertEqual(bridge.record(db,pid,a,ar)['outcome'],'positive')
        with self.assertRaises(ValueError):bridge.record(db,pid,a,ar)
        with self.assertRaises(ValueError):cm.decide(db,pid,cid,'approved')
        b,br=self.trial(db,pid,cid,2,gain=True)
        bridge.record(db,pid,b,br)
        cm.decide(db,pid,cid,'approved')
        self.assertEqual(cm.retrieve(db,pid,1,'人物选择')[0]['id'],cid)
        for i in (3,4):
            c,cr=self.trial(db,pid,cid,i,gain=False);bridge.record(db,pid,c,cr)
        self.assertEqual(cm.list_cases(db,pid)[0]['status'],'retired')
        self.assertEqual(cm.retrieve(db,pid,1,'人物选择'),[])

    def test_relink_only_version_identical_private_db(self):
        import sqlite3
        db,pid,cid=self.active_case()
        wrong=self.root/'wrong.db'
        with closing(sqlite3.connect(wrong)) as empty:empty.execute('CREATE TABLE wrong(id INT)')
        with self.assertRaises(ValueError):bridge.relink(db,pid,cid,wrong)
        path=self.root/'moved.db'
        with closing(sqlite3.connect(path)) as copy:self.db.backup(copy)
        self.assertEqual(bridge.relink(db,pid,cid,path)['status'],'relinked')
        self.assertTrue(bridge.source_live(bridge.link(db,pid,cid)))

    def test_blind_rejects_null_treatment_and_reused_paths(self):
        db,pid,cid=self.active_case()
        a,b=self.root/'a.db',self.root/'b.db'
        bridge.trial_copies(db,pid,cid,a,b)
        with self.assertRaises(ValueError):bridge.trial_copies(db,pid,cid,a,b)
        self._fill_original(a,pid,'控制稿',[]);self._fill_original(b,pid,'实验稿但未入创作提示',[])
        with self.assertRaises(ValueError):bridge.prepare_blind(db,pid,cid,a,b,'writer',1,1,self.root/'not-created')
