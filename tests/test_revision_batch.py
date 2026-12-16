"""Historical multi-chapter proposals remain separate from formal manuscripts."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from novelkit import revision_batch as rb, safety
from novelkit.db import DB

BODY = "陆沉将信件交给姜璃，随后回山调查来客。" * 20 + "他把旧木剑放在桌上。"


class RevisionBatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "test.db"
        self.db = DB(self.path)
        self.pid = self.db.create_project("book", "测试小说")
        self.other = self.db.create_project("other", "其他小说")
        for no in range(1, 10):
            self.db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,?,?,?)", (self.pid, no, str(no), BODY))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def proposal_model(self, *, no=2, quote="他把旧木剑放在桌上。", stale=False):
        model = Mock()
        def answer(system, user, **kw):
            p = json.loads(user)
            return dict(basis="stale" if stale else p["basis"], changes=[dict(no=no, edits=[dict(before=quote, after="他把旧木剑收回鞘中。")])])
        model.json.side_effect = answer
        return model

    def packet(self):
        return rb.propose(self.db, self.pid, self.proposal_model(), 2, 3, "调整道具去向")

    def reviewer(self, *, high=False, fake=False):
        model = Mock()
        def answer(system, user, **kw):
            p = json.loads(user)
            ch = int(next(iter(p["chapters"])))
            issue = dict(chapter=ch, severity="high", message="道具矛盾", fix="检查前文", evidence="虚构证据" if fake else "陆沉将信件交给姜璃")
            return dict(versions=p["versions"], issues=[issue] if high or fake else [])
        model.json.side_effect = answer
        return model

    def test_proposal_isolated_and_exact_edit(self):
        packet = self.packet()
        self.assertEqual(packet["bodies"]["2"], BODY.replace("他把旧木剑放在桌上。", "他把旧木剑收回鞘中。"))
        self.assertEqual(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=2", (self.pid,)), BODY)
        self.assertEqual(list(packet["bodies"]), ["2"])
        self.assertFalse(self.db.val("SELECT COUNT(*) FROM chapter_version"))

    def test_invalid_targets_and_stale_proposal(self):
        for model in (self.proposal_model(no=4), self.proposal_model(quote="陆沉将信件交给姜璃"), self.proposal_model(stale=True)):
            with self.assertRaises(ValueError):
                rb.propose(self.db, self.pid, model, 2, 3, "修改")

    def test_review_windows_and_no_canonical_write(self):
        model = self.reviewer()
        packet = self.packet()
        report = rb.review(self.db, self.pid, model, packet, 3)
        self.assertEqual(report["status"], "scope_passed")
        self.assertEqual(report["reviewed"], [1, 6])
        self.assertEqual(report["unreviewed_suffix"], 3)
        self.assertFalse(report["canonical_write_allowed"])
        self.assertEqual(model.json.call_count, 2)
        windows = [list(json.loads(c.args[1])["chapters"]) for c in model.json.call_args_list]
        self.assertEqual(windows, [["1", "2", "3", "4", "5"], ["5", "6"]])
        self.assertEqual(report["packet_hash"], rb.digest(packet))

    def test_blocked_review_and_fake_evidence(self):
        packet = self.packet()
        self.assertEqual(rb.review(self.db, self.pid, self.reviewer(high=True), packet)["status"], "blocked")
        with self.assertRaises(ValueError):
            rb.review(self.db, self.pid, self.reviewer(fake=True), packet)

    def test_source_changes_and_project_mismatch_invalidate_packet(self):
        packet = self.packet()
        with self.assertRaises(ValueError):
            rb.check(self.db, self.other, packet)
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=9", (BODY + "变更", self.pid))
        self.db.commit()
        with self.assertRaises(ValueError):
            rb.review(self.db, self.pid, self.reviewer(), packet)

    def test_missing_chapter_or_overlapping_edit_rejected(self):
        with self.assertRaises(ValueError):
            rb._apply(BODY, [dict(before="他把旧木剑放在桌上。", after="甲"), dict(before="旧木剑放在桌上。", after="乙")])
        self.db.ex("DELETE FROM chapter WHERE project_id=? AND no=8", (self.pid,))
        self.db.commit()
        with self.assertRaises(ValueError):
            self.packet()

    def test_clean_includes_lazy_project_tables(self):
        for table in ("creative_checkpoint", "craft_case"):
            self.db.ex(f"CREATE TABLE {table}(project_id INTEGER)")
            self.db.ex(f"INSERT INTO {table} VALUES(?),(?)", (self.pid, self.other))
        self.db.commit()
        plan = safety.plan_clean_project(self.path, "book", with_files=False)
        self.assertEqual(plan["rows"]["craft_case"], 1)
        safety.apply_clean_project(self.path, plan)
        for table in ("creative_checkpoint", "craft_case"):
            self.assertEqual([r[0] for r in self.db.q(f"SELECT project_id FROM {table}")], [self.other])


if __name__ == "__main__":
    unittest.main()
