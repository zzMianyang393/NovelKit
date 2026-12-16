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
