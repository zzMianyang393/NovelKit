import unittest

from novelkit import deep_study as ds, study_reaudit as ra
from study_fixtures import audit
import test_study_lifecycle as lifecycle


class ReauditTests(unittest.TestCase):
    setUp=lifecycle.LifecycleTests.setUp
    tearDown=lifecycle.LifecycleTests.tearDown
    response=lifecycle.LifecycleTests.response
    model=lifecycle.LifecycleTests.model
    old_rows=lifecycle.LifecycleTests.old_rows

    def prepare(self):
        self.old_rows(4)
        ra.install(self.db)

    def test_sorted_deterministic_capped_shortlist_and_scope(self):
        self.prepare()
        a=ra.plan(self.db,self.m,self.text,rate=100,limit=2)
        self.assertEqual(a,ra.plan(self.db,self.m,self.text,rate=100,limit=2))
        self.assertEqual(a['eligible'],4);self.assertEqual(len(a['units']),2)
        self.assertEqual(ra.plan(self.db,self.m,self.text,rate=100,scope='formal')['eligible'],0)
        self.assertEqual(ra.plan(self.db,self.m,self.text,rate=0)['eligible'],0)

    def test_comparison_distinguishes_declared_models_and_disagreement(self):
        self.prepare()
        a=ra.request(self.db,self.m,self.text,2,'synthetic A')[0]
        b=ra.request(self.db,self.m,self.text,2,'synthetic B')[0]
        self.assertEqual(a['payload'],b['payload'])
        self.assertNotEqual(a['request_id'],b['request_id'])
        self.assertNotIn('memory',b['payload'])
        ra.submit(self.db,self.m,self.text,2,'synthetic A',a['request_id'],audit(a['payload']))
        ra.submit(self.db,self.m,self.text,2,'synthetic B',b['request_id'],audit(b['payload'],'contradicted'))
        [x]=ra.comparison(self.db,2)
        self.assertTrue(x['decision_disagreement'])
        self.assertEqual(x['factual_disagreements'],['summary'])
        self.assertFalse(x['identity_verified'])
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],4)
        self.assertEqual(ra.plan(self.db,self.m,self.text,rate=100,limit=30)['eligible'],3)
        with self.assertRaises(ValueError):ra.request(self.db,self.m,self.text,2,'SYNTHETIC B')

    def test_explicit_quarantine_and_stale_model_rejected(self):
        self.prepare()
        old=ra.request(self.db,self.m,self.text,3,'old request')[0]
        q=ra.request(self.db,self.m,self.text,2,'reviewer C')[0]
        r=ra.submit(self.db,self.m,self.text,2,'reviewer C',q['request_id'],audit(q['payload'],'after_cutoff'),quarantine_on_revise=True)
        self.assertEqual(r['isolation']['queued_units'],3)
        self.assertEqual(ds.prefix(self.db,self.m,self.text)[0],1)
        with self.assertRaises(ValueError):
            ra.submit(self.db,self.m,self.text,3,'old request',old['request_id'],audit(old['payload']))
        self.assertEqual(ra.comparison(self.db,2)[0]['reviews'][0]['decision'],'revise')
        self.assertEqual(ds.life.history(self.db,2)['legacy']['status'],'quarantined')
