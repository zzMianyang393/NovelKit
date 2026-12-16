import tempfile
import unittest
from pathlib import Path

from novelkit.context import _profile
from novelkit.db import DB
from novelkit.knowledge import upsert_character


class CharacterDisclosureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / 'fixture.db')
        # Isolated fixture only; the manuscript database is never opened here.
        self.pid = self.db.ex("INSERT INTO project(slug,title) VALUES('fixture','测试')")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def seed(self, **extra):
        data = dict(name='苏小小', first_chapter=16, background='药庐烧火杂役',
                    secret='九尾天狐皇族遗脉', secret_from=450,
                    disclosures=[dict(from_chapter=20, background='药庐杂役，毒医初露')])
        data.update(extra)
        return upsert_character(self.db, self.pid, data, 0)

    def profile(self, no):
        row = self.db.one('SELECT * FROM character WHERE name=?', ('苏小小',))
        return _profile(self.db, self.pid, row, no)

    def test_staged_background_and_final_secret_have_separate_gates(self):
        self.seed()
        early = self.profile(12)
        self.assertIn('药庐烧火杂役', early)
        self.assertNotIn('毒医', early)
        self.assertNotIn('九尾天狐', early)
        self.assertIn('毒医', self.profile(20))
        self.assertNotIn('九尾天狐', self.profile(449))
        self.assertIn('九尾天狐', self.profile(450))

    def test_unwritten_first_appearance_can_be_corrected(self):
        self.seed()
        self.seed(first_chapter=12)
        self.assertEqual(12, self.db.val('SELECT first_chapter FROM character'))

    def test_later_plan_does_not_overwrite_observed_first_appearance(self):
        cid = self.seed(first_chapter=12)
        upsert_character(self.db, self.pid, dict(name='苏小小'), 12)
        self.seed(first_chapter=16)
        self.assertEqual(12, self.db.val('SELECT first_chapter FROM character WHERE id=?', (cid,)))

    def test_invalid_disclosure_does_not_open_public_fields(self):
        self.seed(disclosures=[dict(from_chapter='bad', background='九尾天狐'),
                               dict(from_chapter=0, background='九尾天狐')])
        self.assertNotIn('九尾天狐', self.profile(12))


if __name__ == '__main__':
    unittest.main()
