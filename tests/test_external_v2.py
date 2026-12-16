"""Exercise the file bridge against the actual V2 workflow, without a network."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from novelkit import external, pipeline
from novelkit.config import load_config
from novelkit.db import DB, text_digest
from novelkit.llm import LLMError
from test_creative_v2 import Model, BODY
from test_batch1_pipeline_reliability import _sample_extract


class ExternalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = DB(self.root / "test.db")
        self.pid = self.db.create_project("bridge", "代跑实验", genre="玄幻")
        self.project = dict(self.db.project("bridge"))
        self.cfg = external.configure(load_config())
        self.cfg["writing"]["save_chapter_files"] = False
        self.db.ex("INSERT INTO chapter(project_id,no,title,status,outline) VALUES(?,1,?,'planned',?)",
                   (self.pid, "山门来客", '{"goal":"查明来意"}'))
        self.db.commit()
        self.llm = self.adapter()

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def adapter(self, session="default", namespace="bridge", routes=None):
        llm = external.ExternalLLM(self.root / "exchange", namespace, session, routes)
        llm.chapter = 1
        return llm

    def call(self, llm=None):
        return (llm or self.llm).json("系统", "用户", task="review_editor")

    def reply(self, pending, content, request_id=None):
        req = external.read_json(pending.request)
        external.write_json(pending.response, {"request_id": request_id or req["request_id"], "content": content})
        return req

    def test_pending_then_replay(self):
        with self.assertRaises(external.PendingExternal) as cm:
            self.call()
        req = self.reply(cm.exception, {"issues": []})
        self.assertEqual(req["task"], "review_editor")
        self.assertEqual(self.call(self.adapter()), {"issues": []})

    def test_rejects_wrong_response_id(self):
        with self.assertRaises(external.PendingExternal) as cm:
            self.call()
        self.reply(cm.exception, {"issues": []}, "stale")
        with self.assertRaisesRegex(LLMError, "request_id"):
            self.call()

    def test_prompt_chapter_session_and_project_isolation(self):
        with self.assertRaises(external.PendingExternal) as cm:
            self.call()
        self.reply(cm.exception, {})
        for llm in (self.adapter("retry"), self.adapter(namespace="another")):
            with self.assertRaises(external.PendingExternal):
                self.call(llm)
        self.llm.chapter = 2
        with self.assertRaises(external.PendingExternal):
            self.call()
        self.llm.chapter = 1
        with self.assertRaises(external.PendingExternal):
            self.llm.json("系统", "新正文", task="review_editor")

    def test_task_routing_label_is_bound_to_request(self):
        llm = self.adapter(routes={"review_editor": "reviewer-A", "default": "writer-B"})
        with self.assertRaises(external.PendingExternal) as cm:
            self.call(llm)
        req = self.reply(cm.exception, {})
        self.assertEqual(req["model_label"], "reviewer-A")
        with self.assertRaises(external.PendingExternal):
            self.call(self.adapter(routes={"review_editor": "reviewer-C"}))

    def test_request_tampering_rejected(self):
        with self.assertRaises(external.PendingExternal) as cm:
            self.call()
        self.reply(cm.exception, {})
        req = external.read_json(cm.exception.request)
        req["messages"][0]["content"] = "changed"
        external.write_json(cm.exception.request, req)
        with self.assertRaisesRegex(LLMError, "请求文件已变更"):
            self.call()

    def test_actual_pipeline_pauses_resumes_and_extracts(self):
        model = Model()
        tasks = []
        with patch("novelkit.creative.scorer.score_chapter", return_value={"passed": True, "vetoes": []}):
            for _ in range(12):
                try:
                    external.advance(self.db, self.pid, self.project, self.cfg, self.adapter(), 1)
                    break
                except external.PendingExternal as pending:
                    req = external.read_json(pending.request)
                    task = req["task"]
                    tasks.append(task)
                    sys, user = [m["content"] for m in req["messages"][:2]]
                    if task == "story_state":
                        result = {"text_hash": text_digest(BODY), "events": [], "beliefs": []}
                    elif task == "extract":
                        row = self.db.one("SELECT text,extract_status FROM chapter WHERE project_id=? AND no=1", (self.pid,))
                        self.assertEqual(row["text"], BODY)
                        self.assertEqual(row["extract_status"], "pending")
                        self.assertFalse(self.db.val("SELECT COUNT(*) FROM flag WHERE kind='抽取失败'"))
                        result = _sample_extract(1)
                    else:
                        self.assertFalse(self.db.val("SELECT text FROM chapter WHERE project_id=? AND no=1", (self.pid,)))
                        result = model.json(sys, user, task=task) if req["json_mode"] else model.text(sys, user, task=task)
                    self.reply(pending, result)
            else:
                self.fail("bridge failed to converge")
        self.assertEqual(tasks, ["creative_plan", "write", "review_editor", "review_reader", "story_state", "extract"])
        self.assertEqual(self.db.val("SELECT extract_status FROM chapter WHERE project_id=? AND no=1", (self.pid,)), "done")
        self.assertEqual(pipeline.next_chapter_no(self.db, self.pid), 2)

    def test_disabled_v2_rejected(self):
        with self.assertRaises(ValueError):
            external.configure({"writing": {"creative_v2": False}})


if __name__ == "__main__":
    unittest.main()
