"""Research notes never masquerade as source text; cases enter existing memory pending."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from novelkit import literary_study as ls, craft_memory
from novelkit.db import DB
from novelkit.external import ExternalLLM, PendingExternal, write_json


class StudyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = DB(self.root / "test.db")
        self.pid = self.db.create_project("study", "研究")
        self.p = ls.source_packet("例书", "例作者", "criticism_note", "https://example.org/article",
            "评论", "这里是一份自己撰写的研读笔记，不是小说原文。主人公在遇到难题时选择付出代价而不是等待他人施救。", rights="original_research_note")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def response(self, p=None):
        p = p or self.p
        return dict(source_id=p["source_id"], cases=[dict(dimension="character",
            situation="修炼选择", weak="等待帮助", preferred="主动权衡代价", reason="体现人物目标",
            conditions="能力允许选择", exceptions="无选择的困局", test="比较同一冲突的两种原创写法",
            evidence="选择付出代价", tags=["修炼","主动性"])])

    def test_source_mutation_rejected(self):
        p = dict(self.p, material=self.p["material"]+"变更")
        with self.assertRaises(ValueError):
            ls.verify_source(p)

    def test_rights_and_origin(self):
        for origin, rights in (("http://example.org", "original_research_note"), ("https://example.org", "authorized_for_analysis")):
            with self.assertRaises(ValueError):
                ls.source_packet("书","作者","criticism_note",origin,"评论",self.p["material"],rights=rights)

    def test_secondary_cannot_claim_text_level(self):
        r = self.response()
        r["cases"][0]["dimension"] = "dialogue"
        with self.assertRaises(ValueError):
            ls.validate(r, self.p)
        r = self.response()
        r["cases"][0]["evidence"] = "编造证据"
        with self.assertRaises(ValueError):
            ls.validate(r, self.p)

    def test_authorized_excerpt_scope(self):
        p = ls.source_packet("书","作者","authorized_excerpt","local:sample","第1章",self.p["material"],rights="authorized_for_analysis")
        r = self.response(p)
        r["cases"][0]["dimension"] = "dialogue"
        self.assertEqual(ls.validate(r,p)["evidence_level"],"excerpt_local")

    def test_queue_pending_idempotent_and_no_source_quote_in_retrieval(self):
        r = ls.validate(self.response(), self.p)
        ids = ls.queue(self.db,self.pid,self.p,r)
        self.assertEqual(ids,ls.queue(self.db,self.pid,self.p,r))
        self.assertEqual(craft_memory.retrieve(self.db,self.pid,1,"修炼"),[])
        row = craft_memory.list_cases(self.db,self.pid)[0]
        self.assertEqual(row["status"],"pending")
        self.assertIn(self.p["source_id"],row["source"])
        self.assertNotIn("evidence",row["data"])
        self.assertIn("例外",row["data"]["reason"])
        craft_memory.decide(self.db,self.pid,ids[0],"approved")
        self.assertTrue(craft_memory.retrieve(self.db,self.pid,1,"修炼"))
        with self.assertRaises(ValueError):
            ls.queue(self.db,self.pid,self.p,dict(r,evidence_level="excerpt_local"))

    def test_real_external_request_resume(self):
        llm = ExternalLLM(self.root / "exchange", ["study", self.p["source_id"]])
        llm.chapter = 1
        with self.assertRaises(PendingExternal) as c:
            ls.study(llm,self.p)
        import json
        request = json.loads(c.exception.request.read_text(encoding="utf-8"))
        self.assertEqual(request["task"],"literary_study")
        write_json(c.exception.response,dict(request_id=request["request_id"],content=self.response()))
        self.assertEqual(ls.study(llm,self.p)["status"],"provisional")


if __name__ == "__main__":
    unittest.main()
