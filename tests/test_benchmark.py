"""Blind packets are version-bound and scored without model-side judgment."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import benchmark as b
from novelkit.db import DB
from test_creative_v2 import BODY, FIXED


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.v1 = self.root / "v1.db"
        self.v2 = self.root / "v2.db"
        self.out = self.root / "experiment"
        for path, text in ((self.v1, BODY), (self.v2, FIXED)):
            db = DB(path)
            pid = db.create_project("test", "测试", genre="玄幻")
            for no in (1, 2):
                db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,?,?,?)", (pid, no, str(no), text))
            db.commit()
            db.close()

    def tearDown(self):
        self.tmp.cleanup()

    def prepare(self):
        with patch("novelkit.benchmark.secrets.randbelow", return_value=0):
            return b.prepare(self.v1, self.v2, "test", 1, 2, self.out)

    def rate(self, name="reader"):
        r = b._load(self.out / "blind" / "rating.json")
        r.update(reviewer=name, preference="A", scores={"A": {d: 8 for d in b.DIMENSIONS}, "B": {d: 6 for d in b.DIMENSIONS}})
        path = self.root / (name + ".json")
        b._write(path, r)
        return path

    def test_blind_mapping_and_score(self):
        blind = self.prepare()
        self.assertEqual({p.name for p in blind.iterdir()}, {"A.md", "B.md", "rating.json"})
        self.assertIn(FIXED, (blind / "A.md").read_text())
        self.assertNotIn("V2", (blind / "rating.json").read_text())
        result = b.aggregate(self.out, [self.rate()])
        self.assertEqual(result["preferences"], {"V1": 0, "V2": 1, "tie": 0})
        self.assertEqual(result["delta_v2_minus_v1"]["plot"], 2)

    def test_no_duplicate_reviewer_or_changed_text(self):
        blind = self.prepare()
        path = self.rate()
        with self.assertRaises(ValueError):
            b.aggregate(self.out, [path, path])
        (blind / "A.md").write_text("改动", encoding="utf-8")
        with self.assertRaises(ValueError):
            b.aggregate(self.out, [path])

    def test_missing_range_and_existing_output_rejected(self):
        with self.assertRaises(ValueError):
            b.prepare(self.v1, self.v2, "test", 1, 3, self.out)
        self.prepare()
        with self.assertRaises(FileExistsError):
            self.prepare()

    def test_invalid_rating_rejected(self):
        self.prepare()
        path = self.rate()
        rating = b._load(path)
        rating["scores"]["A"]["plot"] = True
        b._write(path, rating)
        with self.assertRaises(ValueError):
            b.aggregate(self.out, [path])


if __name__ == "__main__":
    unittest.main()
