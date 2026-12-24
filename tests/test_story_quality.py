"""Offline evidence and routing tests, not a measure of literary quality."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import pipeline, review
from novelkit.config import load_config
from novelkit.db import DB
from test_creative_v2 import BODY, FIXED, PLAN, Model


class StoryModel(Model):
    def __init__(self, verdict='ready', *, malformed=False, cosmetic=False):
        super().__init__()
        self.verdict = verdict
        self.malformed = malformed
        self.cosmetic = cosmetic

    def json(self, system, user, *, task=''):
        if task == 'creative_plan' and '失败方案与证据' in user:
            self.tasks.append(task)
            self.body = FIXED
            self.verdict = 'ready'
            return dict(PLAN, rationale='换个说明') if self.cosmetic else dict(PLAN, selected_id='B')
        r = super().json(system, user, task=task)
        if task == 'review_reader' and 'story_quality 对象' in system:
            r['story_quality'] = dict(verdict=self.verdict, reason='原有事件重复，期待没有兑现',
                                      evidence='不存在的句子' if self.malformed else '' if self.verdict=='uncertain' else '陆沉收起账本。',
                                      fix='改变事件选择' if self.verdict!='ready' else '', keep='已有背景', next_question='无')
        return r

    def text(self, system, user, *, task='', stream=False):
        if task == 'creative_repair':
            self.verdict = 'ready'
        return super().text(system, user, task=task, stream=stream)


class StoryQualityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / 'test.db')
        self.pid = self.db.create_project('story-quality', '测试', genre='玄幻')
        self.project = dict(self.db.project('story-quality'))
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,?,'planned',?)", (self.pid,'测试章','{"goal":"查明来意"}'))
        self.db.commit()
        self.cfg = load_config()
        self.cfg['writing'].update(creative_v2=True, creative_max_repairs=1, auto_revise=True, save_chapter_files=False, story_quality_v2='gate')

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def run_model(self, model, vetoes=None):
        with patch('novelkit.creative.scorer.score_chapter', return_value={'passed':True,'vetoes':vetoes or []}), patch('novelkit.pipeline._run_extract_for_saved',return_value=({},'')):
            return pipeline.run_chapter(self.db,self.pid,self.project,self.cfg,model,1,stream=False)

    def text(self):
        return self.db.val('SELECT text FROM chapter WHERE project_id=? AND no=1',(self.pid,), '')

    def reports(self):
        return [x['report'] for r in self.db.q("SELECT detail FROM run_log WHERE action='creative_v2' ORDER BY id") if (x:=json.loads(r['detail']))['stage']=='assessed']

    def test_high_scores_cannot_mask_structural_failure(self):
        self.cfg['writing']['creative_max_repairs']=0
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(StoryModel('replan'))
        self.assertFalse(self.text())
        r, = self.reports()
        self.assertEqual(r['reader']['willingness_to_continue']['score'],8)
        self.assertEqual(r['existing_blockers'],[])
        self.assertEqual(r['blockers'][0]['kind'],'故事构思')

    def test_diagnostic_does_not_change_gate(self):
        self.cfg['writing']['story_quality_v2']='diagnostic'
        m=StoryModel('replan')
        self.run_model(m)
        self.assertEqual(self.text(),BODY)
        self.assertEqual(m.tasks,['creative_plan','write','review_editor','review_reader'])
        r,=self.reports()
        self.assertEqual(r['blockers'],[])
        self.assertEqual(r['story_quality']['findings'][0]['verdict'],'replan')

    def test_invalid_evidence_gate_stops_and_diagnostic_reports_unavailable(self):
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(StoryModel(malformed=True))
        self.assertFalse(self.text())
        self.cfg['writing']['story_quality_v2']='diagnostic'
        self.run_model(StoryModel(malformed=True))
        self.assertEqual(self.text(),BODY)
        self.assertEqual(self.reports()[-1]['story_quality']['diagnosis']['verdict'],'unavailable')

    def test_uncertain_and_disabled_replan_do_not_polish(self):
        for verdict in ('uncertain','replan'):
            m=StoryModel(verdict)
            with self.assertRaises(pipeline.PipelineError):
                self.run_model(m)
            self.assertFalse(self.text())
            self.assertEqual(m.tasks,['creative_plan','write','review_editor','review_reader'])

    def test_structural_replan_then_reassess(self):
        self.cfg['writing']['creative_replan_v2']=True
        m=StoryModel('replan')
        self.run_model(m)
        self.assertEqual(self.text(),FIXED)
        self.assertEqual(m.tasks,['creative_plan','write','review_editor','review_reader']*2)
        self.assertEqual([r['story_quality']['diagnosis']['verdict'] for r in self.reports()],['replan','ready'])

    def test_cosmetic_replan_stops(self):
        self.cfg['writing']['creative_replan_v2']=True
        m=StoryModel('replan',cosmetic=True)
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(m)
        self.assertFalse(self.text())
        self.assertEqual(m.tasks.count('write'),1)

    def test_scene_revision_then_reassess(self):
        m=StoryModel('scene')
        self.run_model(m)
        self.assertEqual(self.text(),FIXED)
        self.assertIn('creative_repair',m.tasks)
        self.assertEqual(m.tasks.count('creative_plan'),1)
        self.assertEqual(m.tasks.count('review_reader'),2)

    def test_ready_does_not_override_existing_veto(self):
        self.cfg['writing']['creative_max_repairs']=0
        with self.assertRaises(pipeline.PipelineError):
            self.run_model(StoryModel(),[dict(message='已有红线',fix='核对')])
        self.assertFalse(self.text())
        self.assertEqual(self.reports()[0]['existing_blockers'][0]['source'],'static')

    def test_off_preserves_legacy_and_schema_is_strict(self):
        self.cfg['writing']['story_quality_v2']='off'
        self.run_model(Model())
        self.assertEqual(self.text(),BODY)
        self.assertNotIn('story_quality',self.reports()[0])
        with self.assertRaises(ValueError):
            review.story_quality_mode({'writing':{'story_quality_v2':True}})
        for row in ({},dict(verdict='ready',reason='理由',keep='无',next_question='无',fix='',evidence='陆')):
            with self.assertRaises(ValueError):
                review.validate_story_quality({'story_quality':row},BODY)


if __name__ == '__main__':
    unittest.main()
