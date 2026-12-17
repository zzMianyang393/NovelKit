"""Version-bound review of carried feedback and semantic conflict repetition.

Diagnostic only: evidence and model judgment are not proof of causality.
"""
from __future__ import annotations

import json

from .db import text_digest
from .workflow import digest

AXES = ("initiator", "mechanism", "outcome")
FEEDBACK_STATES = ("addressed", "partly_addressed", "persists", "not_applicable", "uncertain")


def build_payload(db, pid, no, body, feedback, window=3):
    if type(window) is not int or not 1 <= window <= 5:
        raise ValueError("剧情比较窗口必须为1至5章")
    if not isinstance(feedback, list) or len(feedback) > 6:
        raise ValueError("审稿反馈列表无效")
    prior = {str(r["no"]): {"title": r["title"], "body": r["text"], "version": text_digest(r["text"])}
             for r in db.q("SELECT no,title,text FROM chapter WHERE project_id=? AND no>=? AND no<? AND trim(text)<>'' ORDER BY no", (pid, max(1, no-window), no))}
    items = []
    for item in feedback:
        source = prior.get(str(item["chapter"]))
        if not source or source["version"] != item["version"] or item["evidence"] not in source["body"]:
            continue
        items.append(dict(item, id=digest(item)))
    p = {"chapter": no, "text_hash": text_digest(body), "body": body, "prior": prior, "feedback": items}
    p["basis"] = digest(p)
    return p


def _reason(value):
    return isinstance(value, str) and 1 <= len(value.strip()) <= 600


def _quote(quote, body, optional=False):
    return isinstance(quote, str) and ((optional and quote == "") or (4 <= len(quote.strip()) <= 500 and quote in body))


def validate(data, p):
    if not isinstance(data, dict) or any(data.get(k) != p[k] for k in ("chapter", "text_hash", "basis")):
        raise ValueError("诊断版本不匹配")
    results = data.get("feedback_results")
    expected = {x["id"] for x in p["feedback"]}
    if not isinstance(results, list) or len(results) != len(expected):
        raise ValueError("反馈诊断必须逐项覆盖输入")
    seen, clean_results = set(), []
    for r in results:
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or r["id"] not in expected or r["id"] in seen or r.get("status") not in FEEDBACK_STATES or not _reason(r.get("reason")) or not _quote(r.get("evidence"), p["body"], r.get("status") in ("not_applicable", "uncertain")):
            raise ValueError("反馈诊断编号、结论或正文证据无效")
        seen.add(r["id"])
        clean_results.append({k: r[k] for k in ("id", "status", "reason", "evidence")})
    pairs = data.get("comparisons")
    if not isinstance(pairs, list) or len(pairs) != len(p["prior"]):
        raise ValueError("剧情比较必须覆盖所有输入历史章")
    seen, clean_pairs = set(), []
    for r in pairs:
        if not isinstance(r, dict) or type(r.get("chapter")) is not int or str(r["chapter"]) not in p["prior"] or r["chapter"] in seen or not _reason(r.get("reason")):
            raise ValueError("剧情比较章号或理由无效")
        axes = r.get("axes")
        if not isinstance(axes, dict) or set(axes) != set(AXES) or any(v not in ("same", "different", "uncertain") for v in axes.values()):
            raise ValueError("剧情比较维度无效")
        vals = list(axes.values())
        label = "uncertain" if "uncertain" in vals else "repeated" if vals.count("same") == 3 else "distinct" if vals.count("different") == 3 else "partial"
        if not _quote(r.get("prior_evidence"), p["prior"][str(r["chapter"])]["body"], label == "uncertain") or not _quote(r.get("current_evidence"), p["body"], label == "uncertain"):
            raise ValueError("剧情比较缺少新旧正文逐字证据")
        seen.add(r["chapter"])
        clean_pairs.append({**{k: r[k] for k in ("chapter", "axes", "reason", "prior_evidence", "current_evidence")}, "similarity": label})
    return {"status": "reviewed", "chapter": p["chapter"], "text_hash": p["text_hash"], "basis": p["basis"],
            "prior_versions": {k: v["version"] for k, v in p["prior"].items()}, "feedback": p["feedback"],
            "feedback_results": clean_results, "comparisons": clean_pairs}


def audit(db, pid, no, body, feedback, llm, window=3):
    p = build_payload(db, pid, no, body, feedback, window)
    if not p["prior"]:
        return {"status": "skipped", "reason": "没有可比较的前文"}
    system = """你是跨章创作反馈诊断编辑。只比较实际正文，不以写作计划或分数代替阅读。逐项评估输入feedback是否在本章得到改善：addressed（本章有直接改善证据）、partly_addressed（部分改善）、persists（仍出现）、not_applicable（本章没有适用场景）、uncertain（证据不足）。本章改善不代表以后不会再犯，也不证明反馈是改善原因。对每个prior章节比较三个维度：initiator（冲突的发起机制，不只是人物姓名）、mechanism（决定胜负或局面的关键方法）、outcome（实际利益/关系/能力变化），分别same/different/uncertain。相同器物、场地、连续伏笔不自动等于剧情重复；不同措辞也不自动等于不同套路。只返回JSON：chapter,text_hash,basis（照抄），feedback_results:[{id,status,reason,evidence}],comparisons:[{chapter,axes:{initiator,mechanism,outcome},reason,prior_evidence,current_evidence}]。完整覆盖所有输入项，不增造编号；引用对应正文逐字片段，只有not_applicable/uncertain可无引文。"""
    # Service interruption, budget pauses and external pending requests retain the normal resume path.
    data = llm.json(system, json.dumps(p, ensure_ascii=False), task="progress_review")
    try:
        return validate(data, p)
    except (ValueError, TypeError, KeyError) as e:
        return {"status": "unavailable", "chapter": no, "text_hash": p["text_hash"], "basis": p["basis"], "reason": str(e)}
