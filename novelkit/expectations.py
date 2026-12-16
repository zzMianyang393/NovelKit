"""Evidence-linked reader promises, replayed only from current accepted arcs."""
from __future__ import annotations

import json

from .db import text_digest
from .workflow import digest


def ledger(db, pid, before):
    versions = {str(r["no"]): text_digest(r["title"] + "\n" + r["text"]) for r in db.q(
        "SELECT no,title,text FROM chapter WHERE project_id=? AND no<? AND trim(text)<>''", (pid, before))}
    groups = {}
    for row in db.q("SELECT detail FROM run_log WHERE project_id=? AND action='arc_review_v2' ORDER BY id DESC", (pid,)):
        report = json.loads(row["detail"])
        vv = report.get("versions", {})
        if not vv or "expectation_basis" not in report or any(versions.get(k) != v for k, v in vv.items()) or any(i["severity"] == "high" for i in report["issues"]):
            continue
        groups.setdefault(max(map(int, vv)), []).append(report)
    state = {}
    for end, reports in sorted(groups.items()):
        # A changed earlier window invalidates dependent later transitions.
        report = next((r for r in reports if r["expectation_basis"] == digest(state)), None)
        if report:
            for item in report["expectation_updates"]:
                state[item["id"]] = item
    return state


def active(state, no, limit=12):
    return sorted((v for v in state.values() if v["status"] != "fulfilled"),
                  key=lambda v: (v["target"] or 10**9, v["chapter"], v["id"]))[:limit]


def render(db, pid, no, budget=2400):
    if not 0 <= budget <= 8000:
        raise ValueError("expectation_context_chars 超出范围")
    out = []
    for item in active(ledger(db, pid, no), no):
        compact = {k: v for k, v in item.items() if k != "evidence"}
        compact["due"] = bool(item["target"] and item["target"] <= no)
        if len(json.dumps(out + [compact], ensure_ascii=False)) <= budget:
            out.append(compact)
    return "\n\n【尚未兑现的读者期待】\n以下是阶段审查提出的期待，不是既成事实；优先推进临近目标章的承诺，不机械强行兑现。\n" + json.dumps(out, ensure_ascii=False) if out else ""


INSTRUCTION = """另返回expectation_basis（照抄）、expectation_updates（可空，最多8项）。每项含id,promise,status,target,chapter,evidence。
新期待编号E{本窗口结束章}-{从1开始的新期待序号}，status=open，promise说明正文建立的具体读者期待，target为建议兑现章号（大于窗口结束章）或0（未定）。已有期待只能引用active_expectations中的id，promise和target原样保留，status为progressed或fulfilled；必须有当前窗口中的逐字证据，不能因为大纲计划兑现就标记fulfilled。无需每次重申未发生变化的期待。"""


def validate(report, state, offered, end, chapters):
    if report.get("expectation_basis") != digest(state):
        raise ValueError("读者期待台账版本不一致")
    updates = report.get("expectation_updates")
    if not isinstance(updates, list) or len(updates) > 8:
        raise ValueError("读者期待更新须为最多8项的列表")
    seen, new_count = set(), 0
    for item in updates:
        if not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not 1 <= len(item[k].strip()) <= 500 for k in ("id", "promise", "status", "evidence")):
            raise ValueError("读者期待字段不合法")
        key, ch, target = item["id"], item.get("chapter"), item.get("target")
        if key in seen or type(ch) is not int or ch not in chapters or type(target) is not int or target < 0 or len(item["evidence"].strip()) < 4 or item["evidence"] not in chapters[ch]["body"]:
            raise ValueError("读者期待重复或证据/章节不合法")
        seen.add(key)
        if key in state:
            old = state[key]
            if key not in offered or old["status"] == "fulfilled" or item["status"] not in ("progressed", "fulfilled") or item["promise"] != old["promise"] or target != old["target"]:
                raise ValueError("不合法的读者期待状态变更")
        else:
            new_count += 1
            if key != f"E{end}-{new_count}" or item["status"] != "open" or (target and target <= end):
                raise ValueError("新读者期待编号、状态或目标章不合法")
    return updates
