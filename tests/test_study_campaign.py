from contextlib import redirect_stderr, redirect_stdout
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from novelkit import study_campaign as sc
from novelkit.llm import BudgetError, LLMError


class CampaignTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'ledger.db'

    def tearDown(self):
        self.tmp.cleanup()

    def test_crash_reservation_blocks_resume(self):
        a=sc.Ledger(self.path,'scope',3,100);key=a.reserve('甲')
        b=sc.Ledger(self.path,'scope',3,100)
        self.assertEqual(b.status()['unresolved_attempts'],1)
        with self.assertRaises(BudgetError):b.reserve('乙')
        a.settle(key,20);self.assertTrue(b.status()['can_continue'])
        with self.assertRaises(ValueError):a.settle(key,20)

    def test_persistent_attempt_and_soft_token_budget(self):
        a=sc.Ledger(self.path,'scope',2,100)
        a.settle(a.reserve('甲'),60)
        b=sc.Ledger(self.path,'scope',2,100);b.settle(b.reserve('乙'),60)
        self.assertEqual(b.status()['reported_tokens'],120)
        with self.assertRaises(BudgetError):a.reserve('甲')
        with self.assertRaises(ValueError):sc.Ledger(self.path,'scope',3,100)
        with self.assertRaises(ValueError):sc.Ledger(self.path,'other',2,100)

    def test_actual_adapter_accounting_and_unknown(self):
        a=sc.Ledger(self.path,'scope',3,1000)
        llm=sc.CampaignLLM({'base_url':'http://localhost:1','api_key':'test'},a,'甲')
        def post(*args):
            llm._last_usage={'total_tokens':30};return 'ok'
        with patch.object(llm,'_post',side_effect=post):
            self.assertEqual(llm.chat([]),'ok')
        self.assertEqual(a.status()['reported_tokens'],30)
        with patch.object(llm,'_post',side_effect=LLMError('HTTP 401 test')):
            with self.assertRaises(LLMError):llm.chat([])
        self.assertEqual(a.status()['unresolved_attempts'],1)
        with self.assertRaises(BudgetError):llm.chat([])

    def test_continue_until_complete_and_isolate_wait(self):
        rows=[{'work':'甲'},{'work':'乙'}]
        responses=[dict(work='甲',status='paused_budget',new_units=2),dict(work='乙',status='waiting'),dict(work='甲',status='complete',new_units=1)]
        with patch.object(sc.ss,'one',side_effect=responses) as one:
            r=sc.drive(rows,object(),evaluator='test',delay=0)
        self.assertEqual(r['new_units'],3);self.assertEqual(one.call_count,3)
        self.assertEqual(r['status'],'waiting')

    def test_bounded_retry_and_no_progress_stop(self):
        a=sc.Ledger(self.path,'scope',3,100)
        response=dict(work='甲',status='blocked',error_type='ValueError',usage={'api_attempts':1})
        with patch.object(sc.ss,'one',return_value=response) as one:
            sc.drive([{'work':'甲'}],object(),evaluator='test',ledger=a,retries=1,delay=0)
        self.assertEqual(one.call_count,2)
        with patch.object(sc.ss,'one',return_value=dict(work='甲',status='paused_budget',new_units=0)) as one:
            sc.drive([{'work':'甲'}],object(),evaluator='test',delay=0)
        self.assertEqual(one.call_count,1)

    def test_api_cli_signals_review_block_as_error(self):
        manifest=Path(self.tmp.name)/'jobs.json'
        rows=[dict(work='甲', file=manifest.with_name('book.txt'),
                   plan=manifest.with_name('plan.json'), db=manifest.with_name('study.db'))]
        argv=[str(manifest), '--api', '--evaluator', 'test', '--ledger', str(self.path),
              '--max-api-attempts', '3', '--max-reported-tokens', '100']
        out=io.StringIO()
        with patch.object(sc.ss, 'jobs', return_value=rows), \
             patch.object(sc, 'scope_for', return_value='scope'), \
             patch.object(sc, 'load_config', return_value={'llm': {
                 'provider': 'openai-compatible', 'base_url': 'http://localhost:1', 'api_key': 'test'}}), \
             patch.object(sc.ss, 'one', return_value=dict(work='甲', status='blocked_review')) as one, \
             redirect_stdout(out), redirect_stderr(io.StringIO()):
            self.assertEqual(sc.main(argv), 1)
        one.assert_called_once()
        payload=json.loads(out.getvalue())
        self.assertEqual(payload['status'], 'blocked')
        self.assertEqual(payload['books'][0]['status'], 'blocked_review')
        self.assertEqual(payload['new_units'], 0)
