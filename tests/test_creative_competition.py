"""Creative competition uses distinct calls, versioned selection and real trial excerpts."""
import json
import unittest
from unittest.mock import patch

from novelkit import creative, creative_competition as cc
from novelkit.llm import LLMError
from test_creative_v2 import PLAN, BODY, FIXED


class CompetitionModel:
    def __init__(self):
        self.tasks = []
        self.interrupt = False
        self.invalid = ''
        self.n = 0

    def json(self, system, user, *, task=''):
        self.tasks.append(task)
        if task == 'creative_diverge':
            return {'pitches': [dict(id=str(i), development='发展'+str(i), consequence='后果', tradeoff='代价', mechanism='方法'+str(i), appeal='魅力', payoff='兑现', future='未来') for i in range(3)]}
        p = json.loads(user)
        if task == 'creative_select':
            return dict(basis=p['basis'], winner='B', reason='实际收益', assessments=[dict(label=k, feasible=k!='B' or self.invalid!='feasible', appeal='吸引力', risk='代价') for k in p['candidates']])
        if task == 'creative_expand':
            return dict(PLAN, basis=p['basis'], reader_beats=[dict(scene=1, emotion='期待', trigger='选择'),dict(scene=1, emotion='满足', trigger='结果')], trial_scene=1, approaches=['对白','行动'])
        if task == 'creative_trial_select':
            return dict(basis=p['basis'], winner='B', reason='行动更明确', findings=[dict(label=k, evidence=v['body'][:8] if self.invalid!='quote' else '虚构引文', reason='具体') for k,v in p['samples'].items()])
        raise AssertionError(task)

    def text(self, system, user, *, task='', stream=False):
        self.tasks.append(task)
        self.n += 1
        if self.interrupt and self.n == 2:
            raise LLMError('中断')
        return BODY if self.n==1 else FIXED


class CompetitionTests(unittest.TestCase):
    def test_separate_selection_and_trial_and_writer_guidance(self):
        m = CompetitionModel()
        d, trace = cc.run(m, {}, '')
        self.assertEqual(m.tasks, ['creative_diverge','creative_select','creative_expand','creative_trial','creative_trial','creative_trial_select'])
        self.assertEqual(d['selected_id'], trace['selection']['labels']['B'])
        self.assertEqual(d['selected_trial']['body'], trace['trials'][int(trace['trial_selection']['labels']['B'])])
        g = json.loads(creative.guidance(d))
        self.assertNotIn('candidates', g)
        self.assertIn('reader_beats', g)
        self.assertIn('trial_note', g)

    def test_resume_after_second_trial_failure(self):
        m = CompetitionModel(); m.interrupt = True
        states = []
        with self.assertRaises(LLMError):
            cc.run(m, {}, '', save=lambda p: states.append(json.loads(json.dumps(p))))
        self.assertEqual(len(states[-1]['trials']), 1)
        m.interrupt = False; m.tasks.clear()
        cc.run(m, {}, '', progress=states[-1])
        self.assertEqual(m.tasks, ['creative_trial','creative_trial_select'])

    def test_reject_infeasible_selection_and_fabricated_quotes(self):
        for bad in ('feasible','quote'):
            m = CompetitionModel(); m.invalid = bad
            with self.assertRaises(ValueError):
                cc.run(m, {}, '')

    def test_no_trials_and_context_change(self):
        m = CompetitionModel()
        d,p = cc.run(m, {}, '', trials=False)
        self.assertNotIn('selected_trial',d)
        self.assertEqual(len(m.tasks),3)
        m.tasks.clear()
        cc.run(m, {}, 'new', trials=False, progress=p)
        self.assertEqual(len(m.tasks),3)

    def test_duplicate_pitch_rejected(self):
        m = CompetitionModel()
        with patch.object(m,'json',return_value={'pitches':[dict(id=str(i), development='同样', consequence='后果', tradeoff='代价', mechanism='方法', appeal='魅力', payoff='兑现', future='未来') for i in range(3)]}):
            with self.assertRaises(ValueError):
                cc.pitches(m,'')


if __name__ == '__main__':
    unittest.main()
