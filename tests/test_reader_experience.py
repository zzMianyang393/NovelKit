import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock,patch
from novelkit import reader_experience as rx, selling_point as sp, creative
from novelkit.db import DB,text_digest
from novelkit.config import load_config
from novelkit.workflow import digest
from test_creative_v2 import BODY,FIXED,PLAN


class ReaderExperienceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.db=DB(Path(self.tmp.name)/"test.db")
        self.pid=self.db.create_project("rx","阅读")
        self.project=dict(self.db.project("rx"))
        self.db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,1,'旧章',?)",(self.pid,BODY))
        self.db.commit()
        self.points=[dict(id="ability",promise="从线索中获取机会",limits="不读取未来")]

    def tearDown(self):
        self.db.close();self.tmp.cleanup()

    def response(self,system,user,**kw):
        p=json.loads(user)
        if kw["task"]=="reader_experience":
            self.assertNotIn("intentions",p);self.assertNotIn("points",p)
            return dict(basis=p["basis"],axes={k:dict(rating="mixed",reason="仍有选择",evidence="陆沉收起账本。") for k in rx.AXES},next_question="来客是谁",strongest="主动分工")
        return dict(basis=p["basis"],beats=[dict(id=x["id"],status="partial",reason="有铺垫",evidence="陆沉收起账本。",observation="等待结果") for x in p["intentions"]],
                    uses=[dict(id=x["id"],status="suggested",reason="仅是线索",evidence="陆沉收起账本。",value="可能获得线索") for x in p["points"]])

    def audit(self):
        m=Mock();m.json.side_effect=self.response
        r=rx.audit(self.db,self.pid,2,FIXED,self.project,PLAN,self.points,m)
        self.assertEqual(r["status"],"reviewed")
        return r,m

    def test_separate_blind_read_and_intent(self):
        r,m=self.audit()
        self.assertEqual([c.kwargs["task"] for c in m.json.call_args_list],["reader_experience","reader_intent_match"])
        self.assertEqual(r["match"]["uses"][0]["status"],"suggested")
        self.assertEqual(r["intentions"][0]["trigger"],PLAN["reader_expectation"])

    def test_resume_read(self):
        r,_=self.audit();m=Mock();m.json.side_effect=self.response
        rx.audit(self.db,self.pid,2,FIXED,self.project,PLAN,self.points,m,observed=r["read"])
        self.assertEqual(m.json.call_count,1)

    def test_invalid_quote_and_scope(self):
        p=rx.payload(self.db,self.pid,2,FIXED,self.project)
        r=self.response("",json.dumps(p),task="reader_experience")
        r["axes"]["emotion"]["evidence"]="虚构引文"
        with self.assertRaises(ValueError):rx.validate_read(r,p)
        m=Mock();m.json.return_value={}
        self.assertEqual(rx.audit(self.db,self.pid,2,FIXED,self.project,PLAN,self.points,m)["status"],"unavailable")

    def test_ledger_accepted_current_and_config_bound(self):
        r,_=self.audit()
        self.db.ex("INSERT INTO chapter(project_id,no,title,text) VALUES(?,2,'新章',?)",(self.pid,FIXED));self.db.commit()
        def log(stage,**kw):
            with self.db.transaction():
                self.db.log(self.pid,"creative_v2",json.dumps(dict(chapter=2,run_id="r",attempt=0,text_hash=text_digest(FIXED),stage=stage,**kw),ensure_ascii=False))
        log("reader_experience",report=r)
        self.assertEqual(sp.ledger(self.db,self.pid,3,self.points),[])
        log("accepted")
        self.assertEqual(sp.ledger(self.db,self.pid,3,self.points)[0]["status"],"suggested")
        self.assertEqual(sp.ledger(self.db,self.pid,3,[dict(self.points[0],limits="changed")]),[])
        self.db.ex("UPDATE chapter SET text=? WHERE project_id=? AND no=1",(FIXED,self.pid));self.db.commit()
        self.assertEqual(sp.ledger(self.db,self.pid,3,self.points),[])

    def test_project_config_and_budget(self):
        self.assertEqual(sp.configured({"selling_points_v2":{"rx":self.points}},"other"),[])
        self.assertEqual(sp.render(self.db,self.pid,2,self.points,0),"")
        with self.assertRaises(ValueError):sp.configured({"selling_points_v2":{"rx":self.points*2}},"rx")

    def test_pipeline_diagnostic_not_gate(self):
        cfg=load_config(Path(self.tmp.name)/"none.json")
        cfg["writing"].update(reader_experience_v2=True,selling_points_v2={"rx":self.points})
        m=Mock();m.json.side_effect=self.response
        with patch("novelkit.creative.plan",return_value=PLAN),patch("novelkit.creative.agents.write",return_value=FIXED),patch("novelkit.creative.assess",return_value={"blockers":[],"issues":[]}):
            body,_=creative.compose(self.db,self.pid,self.project,cfg,m,2,"新章",{"outline":{}},[],stream=False)
        self.assertEqual(body,FIXED)
        logs=[json.loads(x["detail"]) for x in self.db.q("SELECT detail FROM run_log WHERE action='creative_v2'")]
        self.assertEqual(next(x for x in logs if x["stage"]=="reader_experience")["report"]["status"],"reviewed")
        self.assertEqual(logs[-1]["stage"],"accepted")
