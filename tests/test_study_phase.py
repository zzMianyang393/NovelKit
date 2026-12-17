from study_fixtures import audit
import json
import unittest
from unittest.mock import Mock
from novelkit import deep_study as ds, study_phase as phase, study_campaign as campaign
import test_deep_study as fixtures


class PhaseTests(unittest.TestCase):
    setUp=fixtures.DeepStudyTests.setUp
    tearDown=fixtures.DeepStudyTests.tearDown
    response=fixtures.DeepStudyTests.response
    model=fixtures.DeepStudyTests.model

    def history(self,n):
        ds.advance(self.db,self.m,self.text,self.model(),evaluator='test',max_units=n)
        h=[];ds.prefix(self.db,self.m,self.text,history=h);return h

    def answer(self,p):
        if not p['offered']:
            u=dict(id=f"Q{p['end']}-1",question='行动后果？',status='open')
        else:
            old=p['offered'][0];u=dict(id=old['id'],question=old['question'],status='resolved')
        return dict(basis=p['basis'],boundary='open',summary='局部仍开放',updates=[dict(u,reason='文本变化',refs=[dict(unit=p['end'],observation=1)])])

    def test_due_and_replay_clue_lifecycle(self):
        h=self.history(4);m=Mock();m.json.side_effect=lambda s,u,**kw:self.answer(json.loads(u))
        self.assertTrue(phase.advance(self.db,self.m,h,m,'test',2)['due'])
        self.assertEqual(phase.replay(self.db,self.m,h,2)[1]['Q2-1']['status'],'open')
        self.assertEqual(phase.advance(self.db,self.m,h,m,'test',2)['cursor'],4)
        cursor,state=phase.replay(self.db,self.m,h,2)
        self.assertEqual(state['Q2-1']['status'],'resolved')
        self.assertEqual(state['Q2-1']['anchor'],[dict(unit=2,observation=1)])
        self.assertEqual(state['Q2-1']['refs'],[dict(unit=4,observation=1)])
        self.assertEqual(phase.advance(self.db,self.m,h,m,'test',2)['new_phases'],0)
        self.assertEqual(m.json.call_count,2)

    def test_bad_evidence_rejected_and_no_unread(self):
        h=self.history(2);m=Mock();m.json.side_effect=lambda s,u,**kw:self.answer(json.loads(u))
        self.assertEqual(phase.advance(self.db,self.m,h,m,'test',4)['new_phases'],0)
        self.assertEqual(m.json.call_count,0)
        p=phase.payload(self.m,h,{},1,2);r=self.answer(p);r['updates'][0]['refs'][0]['unit']=3
        with self.assertRaises(ValueError):phase.validate(r,p,{})

    def test_corrupt_record_and_config_block(self):
        h=self.history(2);m=Mock();m.json.side_effect=lambda s,u,**kw:self.answer(json.loads(u))
        phase.advance(self.db,self.m,h,m,'test',2)
        with self.assertRaises(ValueError):phase.replay(self.db,self.m,h,3)
        self.db.execute('UPDATE phase_review SET report_id="bad"');self.db.commit()
        with self.assertRaises(ValueError):phase.replay(self.db,self.m,h,2)

    def test_campaign_catches_up_before_reading(self):
        h=self.history(4);self.db.close()
        job=dict(work=self.m['work'],file=self.path,plan=self.root/'plan.json',db=self.root/'study.db')
        from novelkit.external import write_json
        write_json(job['plan'],self.m)
        tasks=[]
        def factory(j,m):
            llm=Mock()
            def reply(s,u,**kw):
                tasks.append(kw['task']);p=json.loads(u)
                if kw['task']=='study_phase':return self.answer(p)
                if kw['task']=='study_quality_review':return audit(p)
                return self.response(p)
            llm.json.side_effect=reply;return llm
        r=campaign.drive([job],factory,evaluator='test',phase_every=2,rounds=2,batch=1,delay=0)
        self.assertEqual(tasks[:2],['study_phase','study_phase'])
        self.assertEqual(r['new_phases'],2);self.assertEqual(r['new_units'],1)
        self.db=ds.connect(job['db'],self.m)
