"""Offline tests of high-level story selection and proposal-only boundaries."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import story_competition as sc, creative_competition as cc
from novelkit.db import DB

BRIEF = dict(genre='玄幻', premise='普通修士在城中开店', goal='开篇让主角取得独立生活的机会', canon=['没有隐藏血脉'])


class Model:
    def __init__(self, bad=''):
        self.tasks = []
        self.bad = bad

    def json(self, system, user, *, task):
        self.tasks.append(task)
        p = json.loads(user)
        if task == 'story_diverge':
            rows = [dict(id=str(i), development=x, mechanism=y, protagonist='主动行动', opposition='对手争利益', appeal='期待具体体验', payoff='实际收益', future='改变处境', stress_test='不新增能力也可继续') for i, (x,y) in enumerate([
                ('独自探索废弃街市', '发现不同用途'), ('举办旧货竞价交易', '竞争取得交易权'), ('拜师学习飞剑', '师徒关系变化')])]
            if self.bad == 'duplicate':
                rows[1]['mechanism'] = '发现，不同 用途！'
            return dict(basis=p['basis'], pitches=rows)
        if task == 'story_select':
            self.public = p['candidates']
            return dict(basis='bad' if self.bad == 'stale' else p['basis'], winner=None if self.bad == 'none' else 'B', reason='比较具体事件',
                        assessments=[dict(label=k, feasible=not (k=='B' and self.bad=='infeasible'), appeal='具体体验', risk='长线不足', evidence='不存在的引文' if self.bad=='quote' else v['development']) for k,v in p['candidates'].items()],
                        pairs=[dict(labels=[a,b], distinct=not (a=='A' and b=='B' and self.bad=='overlap'), reason='比较机制') for a,b in [('A','B'),('A','C'),('B','C')]])
        if task == 'story_expand':
            self.selected = p['selected']
            req = p['request']
            return dict(basis=p['basis'], stages=[dict(goal='目标',event=f'具体事件{i}',payoff='回报',consequence='处境变化',bridge='后续因果') for i in range(3)], chapters=[dict(no=no + (1 if self.bad=='chapter' else 0),title='章名',goal='目标',conflict='冲突',turn='转折',hook='结尾') for no in range(req['start'],req['start']+req['count'])])
        raise AssertionError(task)


class StoryCompetitionTests(unittest.TestCase):
    def test_all_scopes_and_anonymous_selection(self):
        for scope,start in [('book',1),('volume',11),('arc',21)]:
            m=Model()
            r=sc.run(m,scope,BRIEF,start,3)
            self.assertEqual(m.tasks,['story_diverge','story_select','story_expand'])
            self.assertEqual(r['status'],'proposed')
            self.assertEqual([x['no'] for x in r['chapters']], list(range(start,start+3)))
            self.assertEqual(r['selection']['selected_id'],m.selected['id'])
            self.assertTrue(all('id' not in v for v in m.public.values()))
            self.assertEqual(m.public['B']['development'],m.selected['development'])

    def test_no_winner_or_overlap_does_not_expand(self):
        for bad,reason in [('none','no_winner'),('overlap','mechanism_overlap')]:
            m=Model(bad); r=sc.run(m,'book',BRIEF)
            self.assertEqual(r['status'],'blocked')
            self.assertEqual(r['selection']['blocked_reason'],reason)
            self.assertEqual(r['chapters'],[])
            self.assertEqual(m.tasks,['story_diverge','story_select'])

    def test_invalid_outputs_stop(self):
        for bad in ['duplicate','stale','infeasible','quote','chapter']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                sc.run(Model(bad),'arc',BRIEF,10,3)

    def test_invalid_scope_and_budget_before_call(self):
        for scope,start,count in [('book',2,1),('arc',1,21),('x',1,1),('arc',True,1)]:
            m=Model()
            with self.assertRaises(ValueError):
                sc.run(m,scope,BRIEF,start,count)
            self.assertFalse(m.tasks)

    def test_project_forward_only_and_other_project_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=DB(Path(tmp)/'test.db')
            try:
                pid=db.create_project('book','测试',genre='玄幻')
                other=db.create_project('other','别书')
                db.ex("INSERT INTO chapter(project_id,no,title,text,outline) VALUES(?,?,?,?,?)",(pid,1,'正文章','正文不动','{}'))
                db.ex("UPDATE chapter SET summary=? WHERE project_id=? AND no=1",('既有摘要',pid))
                db.ex("INSERT INTO chapter(project_id,no,title,outline) VALUES(?,?,?,?)",(pid,2,'待写章','{}'))
                db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,?,?,?)",(other,99,'其他书','另一正文'))
                db.commit()
                project=db.project('book')
                before=[tuple(r) for r in db.q('SELECT * FROM chapter ORDER BY id')]
                with self.assertRaises(ValueError):
                    sc.project_brief(db,project,BRIEF,'arc',1,1,{})
                with self.assertRaises(ValueError):
                    sc.project_brief(db,project,BRIEF,'book',1,1,{})
                readonly=DB(Path(tmp)/'test.db', readonly=True)
                try:
                    brief=sc.project_brief(readonly,readonly.project('book'),BRIEF,'arc',2,1,{})
                finally:
                    readonly.close()
                self.assertEqual(brief['existing_plans'][0]['title'],'待写章')
                self.assertIn('既有摘要',brief['project_context']['recap'])
                sc.run(Model(),'arc',brief,2,1)
                self.assertEqual([tuple(r) for r in db.q('SELECT * FROM chapter ORDER BY id')],before)
            finally:
                db.close()

    def test_cli_report_without_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp); brief=folder/'brief.json'; out=folder/'proposal.json'
            brief.write_text(json.dumps(BRIEF),encoding='utf-8')
            args=['--scope','book','--brief',str(brief),'--out',str(out),'--count','2']
            with patch('novelkit.llm.build_llm',return_value=Model()):
                self.assertEqual(sc.main(args),0)
            self.assertEqual(json.loads(out.read_text(encoding='utf-8'))['status'],'proposed')
            with self.assertRaises(SystemExit):
                sc.main(args)

    def test_single_chapter_cosmetic_duplicates_rejected(self):
        rows=[dict(id=str(i),development=f'不同剧情{i}',consequence='后果',tradeoff='代价',mechanism=x,appeal='魅力',payoff='兑现',future='未来') for i,x in enumerate(['取剑','取，剑！','交易'])]
        with patch.object(Model,'json',return_value={'pitches':rows}):
            with self.assertRaises(ValueError):
                cc.pitches(Model(),'')


if __name__ == '__main__':
    unittest.main()
