"""Observed craft exposure, human feedback and bounded failure diagnostics."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import craft_memory
from .config import active_slug, load_config, path_of
from .db import DB, text_digest


def _logs(db, pid, action):
    for row in db.q("SELECT detail FROM run_log WHERE project_id=? AND action=? ORDER BY id", (pid, action)):
        yield json.loads(row["detail"])


def runs(db, pid):
    grouped = {}
    for item in _logs(db, pid, "creative_v2"):
        r = grouped.setdefault(item["run_id"], {"id": item["run_id"], "chapter": item["chapter"], "cases": [], "reviews": {}, "accepted": ""})
        stage = item["stage"]
        if stage == "planned":
            r["cases"] = list(dict.fromkeys(item.get("craft_ids", [])))
        elif stage == "assessed":
            r["reviews"][item["attempt"]] = item["report"]["blockers"]
        elif stage == "arc_rejected":
            r["reviews"].setdefault(item["attempt"], []).extend(i for i in item["report"]["issues"] if i["severity"] == "high")
        elif stage == "accepted":
            r["accepted"] = item["text_hash"]
    current = {r["no"]: text_digest(r["text"]) for r in db.q("SELECT no,text FROM chapter WHERE project_id=? AND trim(text)<>''", (pid,))}
    latest = {}
    for r in grouped.values():
        if r["accepted"] and current.get(r["chapter"]) == r["accepted"]:
            latest[r["chapter"]] = r["id"]
    for r in grouped.values():
        r["current"] = latest.get(r["chapter"]) == r["id"]
    return list(grouped.values())


def repeat_diagnosis(previous, blockers):
    """Evidence of repeated categories, not a model-proven causal diagnosis."""
    repeated = {i.get("kind") for i in previous} & {i.get("kind") for i in blockers}
    return [{"kind": kind,
             "prior_attempts": [{k: i.get(k, "") for k in ("message", "fix", "evidence")} for i in previous if i.get("kind") == kind][-3:],
             "current": [{k: i.get(k, "") for k in ("message", "fix", "evidence")} for i in blockers if i.get("kind") == kind][:3]}
            for kind in sorted(k for k in repeated if isinstance(k, str) and k)][:8]


def review_feedback(db, pid, no, budget=1400, window=3):
    """Carry only evidence-backed unresolved findings from accepted, current chapters."""
    if type(budget) is not int or not 0 <= budget <= 6000 or type(window) is not int or not 1 <= window <= 5:
        raise ValueError("审稿反馈字符预算或章节范围无效")
    if budget < 2 or no <= 1:
        return []
    bodies = {r["no"]: r["text"] for r in db.q(
        "SELECT no,text FROM chapter WHERE project_id=? AND no>=? AND no<? AND trim(text)<>''", (pid, max(1, no-window), no))}
    hashes = {ch: text_digest(body) for ch, body in bodies.items()}
    accepted, reports = {}, {}
    # Only relevant assessed/accepted records are returned, not full draft logs.
    for r in db.q("""SELECT detail FROM run_log WHERE project_id=? AND action='creative_v2'
        AND json_extract(detail,'$.chapter')>=? AND json_extract(detail,'$.chapter')<?
        AND json_extract(detail,'$.stage') IN ('accepted','assessed') ORDER BY id DESC""", (pid, max(1, no-window), no)):
        row = json.loads(r["detail"])
        ch, stage = row["chapter"], row["stage"]
        if ch not in hashes or row.get("text_hash") != hashes[ch]:
            continue
        key = (ch, row["run_id"], row["attempt"], row["text_hash"])
        if stage == "accepted":
            accepted.setdefault(ch, key)
        else:
            reports.setdefault(key, row["report"])
    items, seen = [], set()
    for ch, key in sorted(accepted.items(), reverse=True):
        report = reports.get(key)
        if not report or report.get("blockers") != []:
            continue
        for issue in report.get("issues", []):
            if issue.get("severity") not in ("mid", "low") or any(not isinstance(issue.get(k), str) or not issue[k].strip() for k in ("kind", "message", "evidence", "fix")):
                continue
            if issue["evidence"] not in bodies[ch]:
                continue
            identity = (ch, issue["kind"], issue["evidence"])
            if identity in seen:
                continue
            seen.add(identity)
            items.append(dict(chapter=ch, version=hashes[ch], **{k: issue[k] for k in ("severity", "kind", "message", "evidence", "fix")}))
    items.sort(key=lambda i: (i["severity"] != "mid", -i["chapter"]))
    chosen = []
    for item in items:
        if len(chosen) >= 6:
            break
        if len(json.dumps(chosen + [item], ensure_ascii=False)) <= budget:
            chosen.append(item)
    return chosen


def render_feedback(items):
    if not items:
        return ""
    return ("\n\n【近期已入库章节审稿反馈】\n以下是既有审稿意见，不是新剧情事实或自动判定的根因。"
            "本章策划与正文应针对仍相关的问题改变情节或表达；不要重复改写已经入库的历史章节。\n"
            + json.dumps(items, ensure_ascii=False))


def rate(db, pid, case_id, run_id, verdict, reason):
    if verdict not in ("helpful", "neutral", "harmful") or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValueError("人工评价须包含有效结论及1至500字符理由")
    with db.transaction():
        r = next((r for r in runs(db, pid) if r["id"] == run_id), None)
        if not r or not r["current"] or case_id not in r["cases"]:
            raise ValueError("只能评价当前正式正文实际引用过的案例")
        db.log(pid, "craft_feedback_v2", json.dumps(dict(case_id=case_id, run_id=run_id, version=r["accepted"], verdict=verdict, reason=reason.strip()), ensure_ascii=False))


def summarize(db, pid):
    observed = runs(db, pid)
    ratings = {(r["run_id"], r["case_id"]): r for r in _logs(db, pid, "craft_feedback_v2")}
    cases = []
    for case in craft_memory.list_cases(db, pid):
        cid = case["id"]
        exposed = [r for r in observed if cid in r["cases"]]
        reviewed = [r for r in exposed if r["reviews"]]
        current = [r for r in reviewed if r["current"]]
        tags = set(case["data"].get("tags", [])) if case["kind"] == "lesson" else set()
        def matches(r, attempt):
            return bool(tags & {i.get("kind") for i in r["reviews"][attempt]})
        human = {k: 0 for k in ("helpful", "neutral", "harmful")}
        for r in current:
            rating = ratings.get((r["id"], cid))
            if rating and rating["version"] == r["accepted"]:
                human[rating["verdict"]] += 1
        cases.append(dict(id=cid, kind=case["kind"], status=case["status"], referenced_runs=len(exposed),
                          reviewed_runs=len(reviewed), current_accepted_runs=len(current),
                          current_initial_tag_matches=sum(matches(r, min(r["reviews"])) for r in current) if tags else None,
                          current_final_tag_matches=sum(matches(r, max(r["reviews"])) for r in current) if tags else None,
                          human_feedback=human, current_run_ids=[r["id"] for r in current]))
    return {"note": "引用次数、审核相关性和人工评价；不代表案例的因果效果，不自动批准或调整检索权重。", "cases": cases}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default="")
    ap.add_argument("--db", type=Path)
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("report")
    p = sub.add_parser("rate")
    p.add_argument("case_id", type=int)
    p.add_argument("run_id")
    p.add_argument("verdict", choices=("helpful", "neutral", "harmful"))
    p.add_argument("reason")
    args = ap.parse_args(argv)
    cfg = load_config()
    db = DB(args.db or path_of(cfg, "db"))
    try:
        project = db.project(active_slug(cfg, args.project))
        if not project:
            ap.error("项目不存在，请指定--project")
        if args.action == "rate":
            rate(db, project["id"], args.case_id, args.run_id, args.verdict, args.reason)
        print(json.dumps(summarize(db, project["id"]), ensure_ascii=False, indent=2))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
