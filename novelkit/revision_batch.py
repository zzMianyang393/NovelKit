"""Stage and review historical multi-chapter edits without mutating canon."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .config import active_slug, load_config, path_of
from .db import DB
from .llm import MockLLM, build_llm
from .textutil import word_count


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def snapshot(db, pid):
    book = db.one("SELECT slug,title,genre,premise,style,pov,target_words,tone,meta FROM project WHERE id=?", (pid,))
    if book is None:
        raise ValueError("作品不存在")
    rows = [dict(r) for r in db.q("SELECT no,title,outline,text FROM chapter WHERE project_id=? AND trim(text)<>'' ORDER BY no", (pid,))]
    return dict(book), {r["no"]: r for r in rows}


def signature(book, rows):
    return digest([book, {str(no): digest(row) for no, row in rows.items()}])


def _range(rows, start, end):
    if type(start) is not int or type(end) is not int or not 1 <= start <= end or end - start >= 5:
        raise ValueError("每批修订连续1至5章")
    if not all(no in rows for no in range(1, max(rows, default=0)+1)) or end not in rows:
        raise ValueError("正式正文缺章或修订范围不存在")


def _apply(body, edits):
    if not isinstance(edits, list) or not 1 <= len(edits) <= 20:
        raise ValueError("每章需要1至20项定位修订")
    spans = []
    for e in edits:
        if not isinstance(e, dict) or not isinstance(e.get("before"), str) or not isinstance(e.get("after"), str):
            raise ValueError("修订字段无效")
        before, after = e["before"], e["after"]
        if len(before.strip()) < 4 or before == after or body.count(before) != 1:
            raise ValueError("修订引文缺失、重复或无变化")
        pos = body.index(before)
        spans.append((pos, pos+len(before), after))
    spans.sort()
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
        raise ValueError("修订范围重叠")
    result = body
    for a, b, text in reversed(spans):
        result = result[:a] + text + result[b:]
    if word_count(result) < 150 or result == body:
        raise ValueError("候选正文过短或无有效变化")
    return result


def propose(db, pid, llm, start, end, reason):
    if isinstance(llm, MockLLM) or not isinstance(reason, str) or not reason.strip():
        raise ValueError("需要真实模型与明确修订目的")
    book, rows = snapshot(db, pid)
    _range(rows, start, end)
    basis = signature(book, rows)
    payload = {"basis": basis, "book": book, "reason": reason, "targets": list(range(start, end+1)),
               "chapters": [rows[n] for n in range(max(1, start-1), min(max(rows), end+2)+1)]}
    system = """你是历史章节修订编辑。根据修订目的和前后文，仅修改targets中的章节，保持无关正文不变。允许只修改部分目标章。返回JSON：basis（照抄），changes:[{no,edits:[{before,after}]}]。before必须是对应章节唯一的逐字原文，after为替换文本。不得改标题或其他章节，不得把计划当事实。"""
    data = llm.json(system, json.dumps(payload, ensure_ascii=False), task="historical_repair")
    if not isinstance(data, dict) or data.get("basis") != basis:
        raise ValueError("修订返回未绑定源版本")
    changes = data.get("changes")
    if not isinstance(changes, list) or not 1 <= len(changes) <= end-start+1:
        raise ValueError("修订列表无效")
    bodies = {}
    for c in changes:
        if not isinstance(c, dict) or type(c.get("no")) is not int or not start <= c["no"] <= end or str(c["no"]) in bodies:
            raise ValueError("修订章节越界或重复")
        bodies[str(c["no"])] = _apply(rows[c["no"]]["text"], c.get("edits"))
    if signature(*snapshot(db, pid)) != basis:
        raise ValueError("正式正文或设定已变化，取消候选稿")
    return {"basis": basis, "project": book["slug"], "start": start, "end": end, "reason": reason, "bodies": bodies}


def check(db, pid, packet):
    book, rows = snapshot(db, pid)
    if packet.get("project") != book["slug"] or packet.get("basis") != signature(book, rows):
        raise ValueError("修订包与当前正式版本不一致")
    start, end = packet["start"], packet["end"]
    _range(rows, start, end)
    bodies = packet.get("bodies")
    if not isinstance(bodies, dict) or not bodies:
        raise ValueError("候选稿为空")
    for key, body in bodies.items():
        if key not in {str(n) for n in range(start, end+1)} or not isinstance(body, str) or word_count(body) < 150 or body == rows[int(key)]["text"]:
            raise ValueError("候选稿章节或正文无效")
    return book, rows


def review(db, pid, llm, packet, lookahead=5):
    if isinstance(llm, MockLLM) or type(lookahead) is not int or not 1 <= lookahead <= 20:
        raise ValueError("需要真实模型，后续复审范围为1至20章")
    book, rows = check(db, pid, packet)
    for key, body in packet["bodies"].items():
        rows[int(key)] = dict(rows[int(key)], text=body)
    first, last = max(1, packet["start"]-1), min(max(rows), packet["end"]+lookahead)
    reports = []
    for start in range(first, last+1, 4):
        window = {str(n): rows[n] for n in range(start, min(start+4, last)+1)}
        if start > first and len(window) == 1:
            break
        versions = {key: digest(row) for key, row in window.items()}
        system = """独立复审候选修订与相邻章节，检查人物认知、因果、伏笔、承诺和连贯性，尤其关注未修改后文是否仍成立。返回JSON：versions（照抄），issues:[{chapter,severity,message,evidence,fix}]。chapter为整数，severity为high/mid/low，evidence必须为对应章逐字原文；没有问题返回空列表。"""
        payload = {"book": book, "versions": versions, "chapters": window, "changed": list(packet["bodies"]), "reason": packet["reason"]}
        data = llm.json(system, json.dumps(payload, ensure_ascii=False), task="historical_review")
        if not isinstance(data, dict) or data.get("versions") != versions or not isinstance(data.get("issues"), list) or len(data["issues"]) > 30:
            raise ValueError("复审版本或格式错误")
        for i in data["issues"]:
            if not isinstance(i, dict) or type(i.get("chapter")) is not int or str(i["chapter"]) not in window or i.get("severity") not in ("high", "mid", "low") or any(not isinstance(i.get(k), str) or not i[k].strip() for k in ("message", "evidence", "fix")) or len(i["evidence"].strip()) < 4 or i["evidence"] not in window[str(i["chapter"])]["text"]:
                raise ValueError("复审问题缺少有效正文证据")
        reports.append(data)
    check(db, pid, packet)
    blocked = any(i["severity"] == "high" for r in reports for i in r["issues"])
    return {"packet_hash": digest(packet), "status": "blocked" if blocked else "scope_passed", "reviewed": [first, last], "unreviewed_suffix": max(rows)-last,
            "canonical_write_allowed": False, "reports": reports}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default="")
    ap.add_argument("--db", type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--from", dest="start", type=int, required=True)
    p.add_argument("--to", dest="end", type=int, required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("review")
    p.add_argument("packet", type=Path)
    p.add_argument("--lookahead", type=int, default=5)
    p.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    cfg = load_config()
    db = DB(args.db or path_of(cfg, "db"), readonly=True)
    try:
        project = db.project(active_slug(cfg, args.project))
        if not project:
            raise ValueError("作品不存在")
        if args.out.exists():
            raise ValueError("输出文件已存在，不覆盖")
        llm = build_llm(cfg)
        result = propose(db, project["id"], llm, args.start, args.end, args.reason) if args.action == "propose" else review(db, project["id"], llm, json.loads(args.packet.read_text(encoding="utf-8-sig")), args.lookahead)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(args.out)
        return int(result.get("status") == "blocked")
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
