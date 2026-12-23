"""Fault injection against the actual story-state projection and backfill."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from novelkit import backfill, story_repair, story_state as ss
from novelkit.db import DB, text_digest


class StoryRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'test.db'
        self.db = DB(self.path)
        self.pid = self.db.create_project('test', '测试')
        self.other = self.db.create_project('other', '隔离')
        self.body = '甲把铜铃交给乙，乙又记下这件事。'
        for pid in (self.pid, self.other):
            for no in range(1, 6):
                self.db.ex('INSERT INTO chapter(project_id,no,title,text,outline) VALUES(?,?,?,?,?)',
                           (pid, no, str(no), self.body, '{}'))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def event(self, no, index=1, description='甲独自掌船', causes=()):
        return dict(id=f'{no}:{index}', description=description, causes=list(causes), evidence='甲把铜铃交给乙')

    def belief(self, ref, topic='船', claim='会掌船'):
        return dict(character='乙', topic=topic, claim=claim, status='confirmed', event_id=ref, evidence='乙又记下这件事')

    def model(self, events, beliefs=()):
        model = Mock()
        model.json.return_value = dict(text_hash=text_digest(self.body), events=events, beliefs=list(beliefs))
        return model

    def capture(self, no, events, beliefs=(), pid=None):
        pid = self.pid if pid is None else pid
        ss.capture(self.db, pid, no, self.body, ss.history(self.db, pid, no), self.model(events, beliefs), require_current=True)

    def seed(self):
        self.capture(1, [self.event(1), self.event(1, 2, '铜铃交给乙')])
        self.capture(2, [self.event(2, causes=['1:1']), self.event(2, 2, '独立记录')], [self.belief('2:1')])
        self.capture(3, [self.event(3, causes=['2:1'])], [self.belief('1:2', '铃', '乙持有铜铃')])
        self.capture(4, [self.event(4, description='另一个独立事件', causes=['1:2'])])
        self.capture(5, [self.event(5, causes=['4:1'])])

    def isolate(self):
        preview = ss.preview_quarantine(self.db, self.pid, '1:1')
        return ss.quarantine_event(self.db, self.pid, '1:1', preview['version'], '误把协助记录为独自掌船')

    def ids(self, pid=None):
        return [e['id'] for e in ss.history(self.db, pid or self.pid, 6)['events']]

    def test_preview_and_transitive_quarantine_preserve_independent_records(self):
        self.seed()
        self.capture(1, [self.event(1)], pid=self.other)
        preview = ss.preview_quarantine(self.db, self.pid, '1:1')
        self.assertEqual(preview['blocked_events'], ['1:1', '2:1', '3:1'])
        self.assertEqual(preview['affected_chapters'], [1, 2, 3])
        self.assertEqual(preview['review_only_chapters'], [4, 5])
        self.assertEqual(len(self.ids()), 7)
        self.assertEqual(len(ss.quarantined(self.db, self.pid)), 0)
        self.isolate()
        self.assertEqual(self.ids(), ['1:2', '2:2', '4:1', '5:1'])
        self.assertEqual([b['topic'] for b in ss.history(self.db, self.pid, 6)['beliefs']], ['铃'])
        self.assertEqual(self.ids(self.other), ['1:1'])
        self.assertEqual(self.db.val("SELECT count(*) FROM run_log WHERE project_id=? AND action='story_state_v2'", (self.pid,)), 5)
        self.assertEqual([r['status'] for r in backfill.status(self.db, self.pid, 1, 5)], ['needs_backfill']*3 + ['current']*2)

    def test_version_guard_replay_and_no_manuscript_change(self):
        self.seed()
        with self.assertRaises(ss.StoryError):
            ss.quarantine_event(self.db, self.pid, '1:1', 'wrong', '误读')
        self.assertFalse(ss.quarantined(self.db, self.pid))
        first = self.isolate()
        again = ss.quarantine_event(self.db, self.pid, '1:1', first['version'], '重复提交')
        self.assertEqual(again['status'], 'already_quarantined')
        with self.assertRaises(ss.StoryError):
            self.capture(1, [self.event(1), self.event(1, 2, '铜铃交给乙')])
        self.assertEqual(self.db.val('SELECT count(*) FROM run_log WHERE action=?', (ss.QUARANTINE_ACTION,)), 1)
        self.assertEqual({r['text'] for r in self.db.q('SELECT text FROM chapter')}, {self.body})

    def test_corrected_version_requires_downstream_rebuild_and_skips_unaffected(self):
        self.seed()
        self.isolate()
        with self.assertRaises(ss.StoryError):
            backfill.run(self.db, self.pid, {}, Mock(), 2, 3)
        model = Mock()
        def response(system, user, **kw):
            payload = json.loads(user)
            no = payload['chapter']
            if no == 1:
                events = [self.event(1, description='甲参与掌船'), self.event(1, 2, '铜铃交给乙')]
            elif no == 2:
                events = [self.event(2, description='乙记录甲参与掌船', causes=['1:1']), self.event(2, 2, '独立记录')]
            elif no == 3:
                events = [self.event(3, description='乙知道甲参与掌船', causes=['2:1'])]
            else:
                self.fail('unaffected chapter requested')
            return dict(text_hash=payload['text_hash'], events=events, beliefs=[])
        model.json.side_effect = response
        # Correcting the root is not sufficient to reactivate the old child records.
        backfill.run(self.db, self.pid, {}, model, 1, 1)
        self.assertNotIn('2:1', self.ids())
        self.assertNotIn('3:1', self.ids())
        result = backfill.run(self.db, self.pid, {}, model, 2, 5)
        self.assertEqual(model.json.call_count, 3)
        self.assertEqual([r['status'] for r in result], ['current']*4)
        self.assertEqual(len(self.ids()), 7)
        self.assertEqual(len(ss.quarantined(self.db, self.pid)), 1)
        self.assertEqual(ss.repair_status(self.db, self.pid)['review_only_chapters'], [4, 5])

    def test_explicit_exposure_recheck_clears_risk_without_rewriting_text(self):
        self.capture(1, [self.event(1)])
        self.capture(2, [self.event(2, description='独立记录')])
        self.isolate()
        self.capture(1, [self.event(1, description='甲参与掌船')])
        self.assertEqual(ss.repair_status(self.db, self.pid)['review_only_chapters'], [2])
        model = self.model([self.event(2, description='独立记录')])
        backfill.run(self.db, self.pid, {}, model, 2, 2)
        model.json.assert_not_called()
        backfill.run(self.db, self.pid, {}, model, 2, 2, recheck_exposed=True)
        model.json.assert_called_once()
        self.assertEqual(ss.repair_status(self.db, self.pid)['review_only_chapters'], [])
        self.assertEqual({r['text'] for r in self.db.q('SELECT text FROM chapter')}, {self.body})

    def test_unbound_legacy_reference_does_not_revive(self):
        self.capture(1, [self.event(1)])
        ss._log(self.db, self.pid, 'story_state_v2', dict(chapter=2, text_hash=text_digest(self.body),
                prior_versions=ss._prior_versions(self.db, self.pid, 2), events=[self.event(2, causes=['1:1'])], beliefs=[]))
        self.assertIn('2:1', self.ids())
        self.isolate()
        self.capture(1, [self.event(1, description='甲参与掌船')])
        self.assertNotIn('2:1', self.ids())
        self.assertEqual(backfill.status(self.db, self.pid, 2, 2)[0]['status'], 'needs_backfill')

    def test_rejected_belief_does_not_restore_old_belief(self):
        self.capture(1, [self.event(1)], [self.belief('1:1', claim='早期认知')])
        self.capture(2, [self.event(2)], [self.belief('2:1', claim='后期认知')])
        preview = ss.preview_quarantine(self.db, self.pid, '2:1')
        ss.quarantine_event(self.db, self.pid, '2:1', preview['version'], '后期认知证据不足')
        self.assertEqual(ss.history(self.db, self.pid, 3)['beliefs'], [])

    def test_concurrent_quarantine_blocks_capture(self):
        self.capture(1, [self.event(1)])
        prior = ss.history(self.db, self.pid, 2)
        model = self.model([self.event(2, description='没有声明因果的事件')])
        result = model.json.return_value
        def respond(*args, **kwargs):
            self.isolate()
            return result
        model.json.side_effect = respond
        with self.assertRaises(ss.StoryError):
            ss.capture(self.db, self.pid, 2, self.body, prior, model, require_current=True)
        self.assertNotIn('2:1', self.ids())

    def test_cli_preview_is_read_only_and_invalid_version_fails(self):
        self.capture(1, [self.event(1)])
        args = ['--db', str(self.path), '--project', 'test']
        self.assertEqual(story_repair.main(args + ['preview', '--event', '1:1']), 0)
        self.assertFalse(ss.quarantined(self.db, self.pid))
        self.assertEqual(story_repair.main(args + ['quarantine', '--event', '1:1', '--version', 'bad', '--reason', '错误']), 1)
        self.assertFalse(ss.quarantined(self.db, self.pid))


if __name__ == '__main__':
    unittest.main()
