"""Author-declared selling points and current accepted evidence, not canon mutation."""
from __future__ import annotations

import json
from .db import text_digest
from .workflow import digest


def configured(w, slug):
    all_points=w.get("selling_points_v2",{})
    if not isinstance(all_points,dict):
        raise ValueError("selling_points_v2 须为项目slug映射")
    points=all_points.get(slug,[])
    if not isinstance(points,list) or len(points)>8:
        raise ValueError("每部作品最多8项核心卖点")
    out=[]
    for p in points:
        if not isinstance(p,dict) or any(not isinstance(p.get(k),str) or not 1<=len(p[k].strip())<=300 for k in ("id","promise","limits")) or any(x["id"]==p["id"] for x in out):
            raise ValueError("核心卖点编号、承诺或边界无效")
        out.append({k:p[k] for k in ("id","promise","limits")})
    return out


def ledger(db,pid,no,points,window=10):
    if not points:
        return []
    rows={r["no"]:dict(r) for r in db.q("SELECT no,title,text FROM chapter WHERE project_id=? AND no>=? AND no<? AND trim(text)<>''",(pid,max(1,no-window-2),no))}
    accepted={}
    reports={}
    for r in db.q("""SELECT detail FROM run_log WHERE project_id=? AND action='creative_v2'
        AND json_extract(detail,'$.chapter')>=? AND json_extract(detail,'$.chapter')<?
        AND json_extract(detail,'$.stage') IN ('accepted','reader_experience') ORDER BY id DESC""",(pid,max(1,no-window),no)):
        x=json.loads(r["detail"]); ch=x["chapter"]
        if ch not in rows or text_digest(rows[ch]["text"])!=x.get("text_hash"):
            continue
        key=(ch,x["run_id"],x["attempt"],x["text_hash"])
        if x["stage"]=="accepted":
            accepted.setdefault(ch,key)
        else:
            reports.setdefault(key,x["report"])
    out=[]
    for ch,key in sorted(accepted.items()):
        r=reports.get(key)
        if not r or r.get("status")!="reviewed" or r.get("points_basis")!=digest(points):
            continue
        if any(int(k) not in rows or digest([rows[int(k)]["title"],rows[int(k)]["text"]])!=v for k,v in r["prior_versions"].items()):
            continue
        for x in r["match"]["uses"]:
            if x["id"] not in {p["id"] for p in points}:
                continue
            if x["status"] not in ("absent","uncertain") and x["evidence"] not in rows[ch]["text"]:
                continue
            out.append(dict(chapter=ch,id=x["id"],status=x["status"],value=x["value"]))
    return out


def render(db,pid,no,points,budget=1800):
    if not points:
        return ""
    if type(budget) is not int or not 0<=budget<=8000:
        raise ValueError("selling_point_context_chars 无效")
    data=dict(points=points,history=[])
    if len(json.dumps(data,ensure_ascii=False))>budget:
        return ""
    for row in reversed(ledger(db,pid,no,points)):
        if len(json.dumps(dict(points=points,history=data["history"]+[row]),ensure_ascii=False))<=budget:
            data["history"].append(row)
    return "\n\n【核心卖点与近期阅读诊断】\n作者声明的承诺与边界优先；历史用途为模型诊断，不是世界设定。suggested只是可能性；没有记录不代表从未展示。避免机械重复，也不要强行扩大能力。\n"+json.dumps(data,ensure_ascii=False)
