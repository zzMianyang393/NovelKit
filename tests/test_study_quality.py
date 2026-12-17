import copy
import unittest

from novelkit import study_quality as quality


BODY = "守门人抬手，犹豫再三。叙述者确认两人事先约好了口令。天还没亮，门仍紧闭。"


def candidate(kind="fiction"):
    return dict(basis="candidate-source", kind=kind,
                summary="守门人犹豫，门仍未开。",
                function="用抬手和停顿分开意图与结果，延迟兑现。",
                observations=[dict(dimension="character", observation="即将行动的停顿维持悬念。",
                                   conditions="结局仍未确认，且等在门外有代价。",
                                   limitation="若后继行为不产生代价，重复停顿只会拖延。",
                                   evidence="守门人抬手，犹豫再三。")], open_questions=["门何时会开？"])


def request(report=None, version_id="version-a"):
    return quality.review_request(
        dict(basis="candidate-source", unit={"unit": 1, "start": 0, "end": len(BODY)}, body=BODY,
             plan_id="synthetic-plan", previous={"summary": "PRIVATE_PREVIOUS"},
             memory={"observations": ["PRIVATE_RECALL"]}), report or candidate(), version_id=version_id)


def verdict(req):
    f = [dict(target=target, verdict="supported", evidence="门仍紧闭。", note="只陈述切点前的状态。", repair="")
         for target in req["payload"]["factual_targets"]]
    c = [dict(target=target, status="pass", mechanism="把手势和行动隔开，使读者看到角色的犹豫。",
              application="原创场景用归还钥匙前的动作预告选择，不复用门卫或同一场景。",
              counterfactual="若他立刻交付，读者无法预期他会改变决定。",
              limitation="只适用于选择尚未兑现时，事事延宕会拖慢节奏。", repair="")
         for target in req["payload"]["creative_targets"]]
    return dict(request_id=req["request_id"], factual=dict(status="pass", checks=f),
                creative=dict(status="pass", checks=c, scope_note="迁移的是动作与结果之间的张力。"), decision="pass")


class StudyQualityTests(unittest.TestCase):
    def test_fresh_review_excludes_prior_and_recall_binds_version(self):
        q = request()
        self.assertNotIn("PRIVATE_PREVIOUS", str(q))
        self.assertNotIn("PRIVATE_RECALL", str(q))
        self.assertEqual(quality.validate_review(verdict(q), q)["decision"], "pass")
        with self.assertRaisesRegex(ValueError, "未绑定"):
            quality.validate_review(verdict(q), request(version_id="version-b"))

    def test_in_place_prompt_modification_invalidates_review(self):
        q = request(); r = verdict(q)
        q["payload"]["body"] += "天亮以后门终于开了。"
        with self.assertRaisesRegex(ValueError, "内容已变化"):
            quality.validate_review(r, q)

    def test_exact_quotes_cannot_override_semantic_rejection(self):
        c = candidate()
        c["summary"] = "守门人已经开门。"
        c["observations"][0]["limitation"] = "这一段没有他们提前共谋的证据。"
        q = request(c); r = verdict(q)
        r["factual"]["checks"][0].update(verdict="after_cutoff", evidence="天还没亮，门仍紧闭。",
                                          note="结果超出已读切点。", repair="改为门仍关着。")
        r["factual"]["checks"][2].update(verdict="contradicted", evidence="叙述者确认两人事先约好了口令。",
                                          note="叙述者已直接确认前提。", repair="删除否定句。")
        with self.assertRaisesRegex(ValueError, "分项冲突"):
            quality.validate_review(r, q)
        r["factual"]["status"] = r["decision"] = "revise"
        self.assertEqual(quality.validate_review(r, q)["decision"], "revise")

    def test_review_cannot_reference_following_unit_or_skip_limitation(self):
        q = request(); r = verdict(q)
        r["factual"]["checks"][0]["evidence"] = "天亮以后门终于开了。"
        with self.assertRaisesRegex(ValueError, "逐字原文"):
            quality.validate_review(r, q)
        r = verdict(q); r["factual"]["checks"].pop(2)
        with self.assertRaisesRegex(ValueError, "未覆盖"):
            quality.validate_review(r, q)

    def test_creative_failure_blocks_even_when_facts_pass(self):
        q = request(); r = verdict(q)
        r["creative"]["checks"][0].update(status="revise", application="", mechanism="",
                                            counterfactual="", limitation="", repair="提出有条件的可迁移机制。")
        r["creative"]["status"] = r["decision"] = "revise"
        self.assertEqual(quality.validate_review(r, q)["decision"], "revise")

    def test_paratext_scope_present_and_no_fiction_bypass(self):
        c = candidate(kind="paratext"); q = request(c)
        self.assertEqual(quality.validate_review(verdict(q), q)["creative"]["checks"], [])
        c["kind"] = "fiction"; c["observations"][0]["dimension"] = "paratext"
        q = request(c)
        with self.assertRaisesRegex(ValueError, "分项冲突"):
            quality.validate_review(verdict(q), q)

    def test_risk_sampling_is_reproducible_independent_of_candidate_version(self):
        c = candidate()
        a = quality.audit_selection("one", 3, c, sample_rate=40)
        revised = copy.deepcopy(c); revised["summary"] = "修订摘要"
        self.assertEqual(a, quality.audit_selection("one", 3, revised, sample_rate=40))
        c["observations"].append(copy.deepcopy(c["observations"][0]))
        self.assertEqual(quality.audit_selection("one", 3, c, sample_rate=0),
                         dict(selected=True, reasons=["reused_evidence"]))
        self.assertTrue(quality.audit_selection("one", 1, revised, sample_rate=100)["selected"])
