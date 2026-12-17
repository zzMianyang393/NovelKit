"""Read prose before revealing author intent; diagnostic, not a quality gate."""
from __future__ import annotations

import json
from .db import text_digest
from .workflow import digest

AXES = ("curiosity", "expectation", "character", "novelty", "emotion", "payoff", "world", "read_on")
RATINGS = ("strong", "mixed", "weak", "not_applicable", "uncertain")
MATCH = ("realized", "partial", "missing", "uncertain")
USES = ("demonstrated", "suggested", "repeated", "absent", "uncertain")


def _text(value, maxlen=500):
    if not isinstance(value, str) or not value.strip() or len(value) > maxlen:
        raise ValueError("阅读诊断字段为空或过长")
    return value


def _quote(q, body, optional=False):
    if not isinstance(q, str) or not ((optional and q == "") or (4 <= len(q.strip()) <= 300 and q in body)):
        raise ValueError("阅读诊断引文不是当前正文逐字证据")
    return q


def payload(db, pid, no, body, project):
    prior = [{"chapter": r["no"], "title": r["title"], "body": r["text"], "version": digest([r["title"], r["text"]])}
             for r in db.q("SELECT no,title,text FROM chapter WHERE project_id=? AND no>=? AND no<? AND trim(text)<>'' ORDER BY no", (pid, max(1,no-2),no))]
    p = dict(chapter=no, text_hash=text_digest(body), body=body, prior=prior,
             book={k: project.get(k,"") for k in ("title","genre","premise")})
    p["basis"] = digest(p)
    return p


def validate_read(r, p):
    if not isinstance(r, dict) or r.get("basis") != p["basis"]:
        raise ValueError("盲读报告版本不匹配")
    axes = r.get("axes")
    if not isinstance(axes, dict) or set(axes) != set(AXES):
        raise ValueError("阅读诊断必须覆盖全部维度")
    clean = {}
    for k, row in axes.items():
        if not isinstance(row, dict) or row.get("rating") not in RATINGS:
            raise ValueError("阅读评价等级无效")
        clean[k] = dict(rating=row["rating"], reason=_text(row.get("reason")),
                        evidence=_quote(row.get("evidence"),p["body"],row["rating"] in ("not_applicable","uncertain")))
    return dict(basis=p["basis"], axes=clean, next_question=_text(r.get("next_question")), strongest=_text(r.get("strongest")))


def intent_payload(p, observed, design, points):
    beats = design.get("reader_beats", [])
    if not isinstance(beats,list) or len(beats)>4:
        raise ValueError("情绪意图无效")
    intentions = [dict(id="B"+str(i+1),scene=b["scene"],emotion=_text(b["emotion"]),trigger=_text(b["trigger"])) for i,b in enumerate(beats)]
    # Ordinary plans lack scene beats: track their explicit reader expectation instead.
    if not intentions and design.get("reader_expectation"):
        intentions = [dict(id="B1",scene=0,emotion="期待",trigger=_text(design["reader_expectation"],1000))]
    q = dict(read=observed, body=p["body"], prior=p["prior"], chapter=p["chapter"],
             text_hash=p["text_hash"], intentions=intentions, points=points)
    q["basis"] = digest(q)
    return q


def validate_match(r,q):
    if not isinstance(r,dict) or r.get("basis")!=q["basis"]:
        raise ValueError("兑现诊断版本无效")
    def rows(key, offered, statuses, field):
        data=r.get(key)
        ids={x["id"] for x in offered}
        if not isinstance(data,list) or len(data)!=len(ids):
            raise ValueError("兑现诊断必须覆盖全部输入")
        clean=[]
        for x in data:
            if not isinstance(x,dict) or x.get("id") not in ids or x.get("status") not in statuses:
                raise ValueError("兑现诊断编号或状态无效")
            ids.remove(x["id"])
            status=x["status"]
            clean.append(dict(id=x["id"],status=status,reason=_text(x.get("reason")),
                              evidence=_quote(x.get("evidence"),q["body"],status in ("missing","absent","uncertain")),
                              **{field:_text(x.get(field))}))
        return clean
    return dict(basis=q["basis"], beats=rows("beats",q["intentions"],MATCH,"observation"),
                uses=rows("uses",q["points"],USES,"value"))


def audit(db,pid,no,body,project,design,points,llm,observed=None,save=lambda x:None):
    p=payload(db,pid,no,body,project)
    if observed is None:
        system="""你是目标题材的模拟读者。只阅读正文及必要前文，不猜测作者策划，不追求给高分。评价本章curiosity好奇、expectation期待、character人物魅力、novelty新鲜感、emotion情绪、payoff兑现、world世界想象、read_on追读；每项strong/mixed/weak/not_applicable/uncertain，并说明具体理由及本章逐字引文（仅不适用或不确定可空）。不是每章都需要高潮。next_question写真实想追问的具体问题或无，strongest写最有效之处或无。只返回JSON：basis照抄,axes:{各维度:{rating,reason,evidence}},next_question,strongest。"""
        try:
            observed=validate_read(llm.json(system,json.dumps(p,ensure_ascii=False),task="reader_experience"),p)
        except (ValueError,TypeError,KeyError) as e:
            return dict(status="unavailable",phase="read",reason=str(e),text_hash=p["text_hash"])
        save(observed)
    else:
        observed=validate_read(observed,p)
    q=intent_payload(p,observed,design,points)
    system="""根据已经完成的模拟盲读报告与正文，对照作者意图和作者声明的核心卖点。逐项判断beats: realized/partial/missing/uncertain；不因策划说要实现就认定实现。逐项判断uses: demonstrated（正文显示新的实际用途或收益）/suggested（仅提出可能性、推测或计划）/repeated（已有用途再用）/absent/uncertain。不得扩大世界设定、不得把推测视为事实；相同卖点可以合理重复。每条提供理由、正文逐字证据（missing/absent/uncertain可空），beats的observation具体描述读者体验，uses的value具体描述本章可见用途或无。只返回JSON：basis照抄,beats:[{id,status,reason,evidence,observation}],uses:[{id,status,reason,evidence,value}]。完整覆盖输入。"""
    try:
        match=validate_match(llm.json(system,json.dumps(q,ensure_ascii=False),task="reader_intent_match"),q)
    except (ValueError,TypeError,KeyError) as e:
        return dict(status="unavailable",phase="match",reason=str(e),text_hash=p["text_hash"],read=observed)
    return dict(status="reviewed",chapter=no,text_hash=p["text_hash"],prior_versions={str(x["chapter"]):x["version"] for x in p["prior"]},
                points_basis=digest(points),intentions=q["intentions"],read=observed,match=match)
