"""Evidence-backed editorial & reader review for a draft or a saved chapter."""
from __future__ import annotations

import json
from pathlib import Path

from .context import build_context, critic_context
from .db import text_digest
from .profile import load_profile
from .prompts import CRITIC_SYS
from .textutil import clean, truncate

QUESTIONS = {
    "action": "本章人物在已知条件下做了什么选择，后面哪件事因此改变，或留下了什么代价",
    "payoff": "伏笔编号、来源章，本章推进、部分兑现或完整回收",
    "hook": "章末留下了读者想追问的什么",
    "reward": "本章爽点，或为下一次兑现新增的具体筹码",
}

READER_QUESTIONS = {
    "hook_pull": "开篇前三段与章末钩子是否勾住追读欲，具体靠什么勾住",
    "pacing": "节奏推进是否顺畅，哪里拖沓、重复或信息过载",
    "payoff_feel": "情绪释放/爽点/反差感是否到位，有没有憋屈或预期落空",
    "drop_risk": "最可能让追读读者弃书或跳章的风险点（无明显风险则写明理由）",
}


def story_quality_mode(cfg):
    mode = cfg.get("writing", {}).get("story_quality_v2", "off")
    if mode not in ("off", "diagnostic", "gate"):
        raise ValueError("story_quality_v2 必须为 off/diagnostic/gate")
    return mode


STORY_QUALITY_PROMPT = """
另给 story_quality 对象：{verdict,reason,evidence,fix,keep,next_question}。
独立于逻辑、文风及分数判断故事的阅读价值：根据题材和实际正文，关注主角是否产生值得追读的行为、事件本身是否有趣、读者期待是否兑现或有效积累。不要因缺少战斗、反转、钩子或道德成长而扣分；安静日常、已知结局也可好看。不得以作者计划代替实际体验。
verdict 只能是 ready（无明确需阻断的故事缺陷）、scene（情节本身可保留，但关键场景的实际呈现明显不足）、replan（事件选择或结果本身缺乏阅读价值，换措辞不能修好）、uncertain（证据不足，无法判断）。reason 给出具体阅读体验和判断层级的理由；evidence 是本章4至500字符的逐字片段，只有 uncertain 可为空；fix 指出可操作的改法，ready 可留空；keep 写值得保留之处或无；next_question 写真实想继续了解的内容或无。
不得用高追读分抵消已发现的结构问题；也不得为了拒稿而虚构问题。故事诊断是模拟读者判断，不是真实留存数据。
"""


def validate_story_quality(data, body):
    row = data.get("story_quality")
    if not isinstance(row, dict) or row.get("verdict") not in ("ready", "scene", "replan", "uncertain"):
        raise ValueError("故事质量报告缺少有效结论")
    verdict = row["verdict"]
    for key in ("reason", "keep", "next_question", "fix"):
        value = row.get(key)
        if not isinstance(value, str) or len(value) > 600 or (not value.strip() and not (key == "fix" and verdict == "ready")):
            raise ValueError("故事质量报告字段无效：" + key)
    evidence = row.get("evidence")
    if not isinstance(evidence, str) or not ((verdict == "uncertain" and evidence == "") or (4 <= len(evidence.strip()) <= 500 and evidence in body)):
        raise ValueError("故事质量诊断缺少当前正文逐字证据")
    return {k: row[k] for k in ("verdict", "reason", "evidence", "fix", "keep", "next_question")}


def get_text(chapter, file=""):
    body = Path(file).read_text(encoding="utf-8-sig") if file else chapter["text"] if chapter else ""
    if not body.strip():
        raise ValueError("缺少待审正文")
    return clean(body)


def resolve_adjacent_drafts(db, pid, no: int, draft_dir: str | Path | None = None, window: int = 2) -> list[dict]:
    """加载第 no 章紧邻的前置章节（默认前 2 章）：候选目录有则优先读候选目录，否则回退数据库收录正文并标明来源。"""
    if no <= 1 or window <= 0:
        return []
    dpath = Path(draft_dir) if draft_dir else None
    out: list[dict] = []
    for pno in range(max(1, no - window), no):
        cand = (dpath / f"ch{pno:04d}_draft.md") if dpath else None
        if cand and cand.exists():
            raw = cand.read_text(encoding="utf-8-sig")
            body = clean(raw)
            first_ln = (raw.lstrip().splitlines() or [""])[0].strip()
            out.append({
                "no": pno,
                "title": first_ln.lstrip("#").strip() if first_ln.startswith("#") else f"第{pno}章",
                "text": body,
                "text_hash": text_digest(body),
                "source_kind": "draft_dir",
                "source_label": f"候选目录 {cand}",
            })
            continue
        row = db.one("SELECT title, text FROM chapter WHERE project_id=? AND no=?", (pid, pno))
        if row and (row["text"] or "").strip():
            body = clean(row["text"])
            out.append({
                "no": pno,
                "title": row["title"] or f"第{pno}章",
                "text": body,
                "text_hash": text_digest(body),
                "source_kind": "db",
                "source_label": f"数据库收录正文（第{pno}章）",
            })
    return out


def _render_adjacent_block(adjacent: list[dict]) -> str:
    if not adjacent:
        return ""
    lines = ["【紧邻前章正文对照（已标注来源，严禁引用未发生之后文）】"]
    for idx, item in enumerate(adjacent):
        # 紧挨上一章（列表最后一项）给较完整篇幅，更前一章给结尾衔接段
        limit = 2200 if idx == len(adjacent) - 1 else 800
        excerpt = item["text"] if len(item["text"]) <= limit else ("……\n" + item["text"][-limit:])
        lines.append(
            f"--- 第{item['no']}章 {item['title']} ｜ 来源：{item['source_label']} ｜ 版本：{item['text_hash']} ---\n"
            f"{excerpt}"
        )
    return "\n\n".join(lines)


def build_prompt(db, pid, project, cfg, no, body, mode: str = "editor", *, draft_dir: str | Path | None = None):
    ctx = build_context(db, pid, no, cfg, project)
    adjacent = resolve_adjacent_drafts(db, pid, no, draft_dir=draft_dir, window=2)
    adj_block = _render_adjacent_block(adjacent)
    body_hash = text_digest(body)
    if mode == "reader":
        system = """你是一位挑剔的网文追读老读者（同时懂连载留存与节奏）。
请完全站在读者阅读体验的角度审读本章，不要当设定警察，只关注“好不好看、爽不爽、会不会点下一章、哪里想划走”。
输出严格 JSON 对象，包含 chapter_no、text_hash、reader_questions、willingness_to_continue、ai_tone 和 issues。
- reader_questions 的每项为 {answer, evidence}，evidence 是本章逐字原句（可空但有具体段落时务必引用）。
- willingness_to_continue 为 {score, evidence, reason}：0–10 整数，表示读完本章后立刻点下一章的意愿，reason 给出核心理由与最值钱的改法。
- ai_tone 为 {score, evidence, reason}：0–10 整数，越高表示 AI 套话/翻译腔/旁白说教越重，附改法。
- issues 为 {severity, kind, message, evidence, fix} 列表（kind 可选：节奏/钩子/爽感/出戏/AI味/弃书点），evidence 须为本章逐字原句。
- 用前情逐项核对发难、翻盘和事后得失。若读者能提前猜完这三步，列明最相似的前章与本章可以改变后果的地方。
- 根据本书故事前提评估本章是否给出了新的实际收益、损失、选择或关系变化，而不是只推进查证过程；不要要求每章强行打脸、反转或升级。区分新的悬念与上一章承诺迟迟不兑现。
不要输出 markdown 代码块或 JSON 以外的文字。"""
        if story_quality_mode(cfg) != "off":
            system += STORY_QUALITY_PROMPT
        parts = [
            f"本书《{project['title']}》（{project.get('genre', '')}）第 {no} 章（正文版本 hash={body_hash}）。",
            f"故事前提：{project.get('premise', '')}",
            f"前情摘要：\n{ctx.get('sections', {}).get('recap', '')}",
        ]
        if adj_block:
            parts.append(adj_block)
        parts.extend([
            f"读者四问键：{json.dumps(READER_QUESTIONS, ensure_ascii=False)}",
            f"待审正文：\n{body}",
        ])
        return system, "\n\n".join(parts)

    history = db.q(
        "SELECT chapter_no,story_time,title,detail,participants FROM timeline_event "
        "WHERE project_id=? AND chapter_no<? ORDER BY chapter_no DESC,seq LIMIT 30",
        (pid, no),
    )
    items = db.q(
        "SELECT name,aliases,detail,rules FROM world_entry "
        "WHERE project_id=? AND category='item' AND (first_chapter=0 OR first_chapter<?) "
        "ORDER BY importance DESC LIMIT 30",
        (pid, no),
    )
    system = CRITIC_SYS.split("输出严格 JSON")[0] + """
额外核验人物的知情、动机、选择、代价和后果，以及关键道具的正式名、简称、获得、转手、使用条件、消耗和损坏。
核对伏笔的来源章、推进、部分兑现与完整回收。禁止把计划当成既成事实，也禁止把后文尚未发生的剧情带入本章。
输出严格 JSON 对象，包含：
- chapter_no（整数）与 text_hash（与待审正文版本一致的字符串）；
- four_questions：每项为 {answer, evidence}，evidence 必须是本章逐字原句；
- character_choices：列表，每项为 {character, choice, consequence, evidence}，回答“本章人物做了什么选择、后果落在哪里”，evidence 为本章逐字原句；
- repetition：列表，每项为 {chapter_no, detail, evidence}，回答“与前面哪一章重复（桥段/动作/套路）”，没有重复则给空数组；
- continuity_issues：列表，每项为 {detail, evidence}，回答“与紧邻前章或前文已定事实/道具/时间线有哪些连贯问题”，没有则给空数组；
- style 与 ai_tone：各为 {score, evidence, reason}（0–10 整数，文风越高越贴合，AI味越高套路越重，附改法）；
- issues：{severity, kind, message, evidence, fix} 列表，evidence 为本章逐字原句，前文依据写入 message；
- item_events：按正文顺序列出关键道具明确发生的获得或发动，字段为 {name, holder, action, evidence}（提及/回忆不算发动，无则空数组）。
"""
    parts = [
        f"本书《{project['title']}》第 {no} 章（正文版本 hash={body_hash}）。篇幅参考约 3000 字。",
        critic_context(db, pid, no, ctx),
        ctx.get("sections", {}).get("world", ""),
        f"故事前提：{project.get('premise', '')}",
        f"文风：{project.get('style', '')} {project.get('tone', '')}",
        f"四问键：{json.dumps(QUESTIONS, ensure_ascii=False)}",
        f"已确认前文道具（仅限第{no}章之前）：{[dict(row) for row in items]}",
        f"已确认前文事件与时间线（仅限第{no}章之前）：{[dict(row) for row in history]}",
    ]
    if adj_block:
        parts.append(adj_block)
    parts.append(f"待审正文（第{no}章，hash={body_hash}）：\n{body}")
    return system, "\n\n".join(parts)


def validate(data, body, mode: str = "editor", *, chapter_no: int | None = None, text_hash: str | None = None):
    q_key = "reader_questions" if mode == "reader" else "four_questions"
    q_spec = READER_QUESTIONS if mode == "reader" else QUESTIONS
    score_keys = ("willingness_to_continue", "ai_tone") if mode == "reader" else ("style", "ai_tone")

    if not isinstance(data, dict) or not isinstance(data.get(q_key), dict):
        raise ValueError(f"审查结果缺少 {q_key}")

    actual_hash = text_hash or text_digest(body)
    if data.get("chapter_no") not in (None, "") and chapter_no:
        try:
            if int(data["chapter_no"]) != int(chapter_no):
                raise ValueError(f"审查结果标注章号（第{data['chapter_no']}章）与待审章号（第{chapter_no}章）不一致")
        except (TypeError, ValueError) as exc:
            if "不一致" in str(exc):
                raise
            raise ValueError(f"审查结果 chapter_no 格式无效：{data['chapter_no']}") from None
    if data.get("text_hash") not in (None, ""):
        if str(data["text_hash"]).strip() != actual_hash:
            raise ValueError(
                f"审查结果正文版本（{data['text_hash']}）与当前待审正文版本（{actual_hash}）不一致，请基于当前版本重审"
            )

    entries = [data[q_key].get(key) for key in q_spec]
    scores = [data.get(k) for k in score_keys]
    issues = data.get("issues")
    if not isinstance(issues, list) or any(not isinstance(entry, dict) for entry in entries + scores + issues):
        raise ValueError("审查结果结构不完整")
    if any(not isinstance(entry.get("answer"), str) or not entry["answer"].strip() for entry in entries):
        raise ValueError("审查四问缺少回答")
    for score in scores:
        if type(score.get("score")) is not int or not 0 <= score["score"] <= 10:
            raise ValueError("评分必须在 0–10 之间")

    # 校验结构化剧情判断字段（角色选择/后果、重复前章、连贯问题）及其逐字引文
    extra_quote_holders: list[dict] = []
    for field_name, required_keys in (
        ("character_choices", ("character", "choice", "consequence")),
        ("repetition", ("detail",)),
        ("continuity_issues", ("detail",)),
    ):
        val = data.get(field_name)
        if val is None:
            continue
        if not isinstance(val, list):
            raise ValueError(f"审查结果字段 `{field_name}` 必须是列表")
        for item in val:
            if not isinstance(item, dict):
                raise ValueError(f"审查结果 `{field_name}` 元素必须是对象")
            for rk in required_keys:
                if not isinstance(item.get(rk), str) or not item[rk].strip():
                    raise ValueError(f"审查结果 `{field_name}` 缺少必填字段 `{rk}`")
            extra_quote_holders.append(item)

    for entry in entries + scores + issues + extra_quote_holders:
        for qk in ("evidence", "quote"):
            if qk not in entry:
                continue
            evidence = entry.get(qk, "")
            if not isinstance(evidence, str) or (evidence and evidence not in body):
                raise ValueError(f"审查引文未出现在当前版本正文：{evidence}")

    out = dict(data)
    out["verified_text_hash"] = actual_hash
    if chapter_no:
        out.setdefault("chapter_no", int(chapter_no))
    return out


def check_items(db, pid, project, no, body, data):
    """按 设定/<slug>/rules.json 的 name_typos 与 tracked_items 核验专名误写与道具流转。"""
    prof = load_profile(project.get("slug", "") if isinstance(project, dict) else project["slug"])
    issues = []
    for bad, good in prof.name_typos.items():
        if bad in body:
            issues.append(dict(
                severity="mid", kind="名称", message=f"疑似专名误写：{bad}",
                evidence=bad, fix=f"核对标准名称「{good}」",
            ))

    item_events = data.get("item_events", [])
    if not isinstance(item_events, list):
        raise ValueError("道具事件必须是列表")
    for event in item_events:
        if not isinstance(event, dict) or not all(
            isinstance(event.get(key), str) and event[key].strip()
            for key in ("name", "holder", "action", "evidence")
        ) or event["evidence"] not in body:
            raise ValueError("道具事件缺少有效原文证据")

    if prof.tracked_items:
        tracked = set(prof.tracked_items)
        holders: dict[tuple[str, str], tuple[str, int]] = {}
        for item_name in tracked:
            history = db.q(
                "SELECT title,participants,chapter_no FROM timeline_event "
                "WHERE project_id=? AND chapter_no<? AND thread=? ORDER BY chapter_no,seq",
                (pid, no, f"道具：{item_name}"),
            )
            for ev in history:
                for holder in (ev["participants"] or "").split("、"):
                    if holder:
                        holders[(item_name, holder)] = (ev["title"], ev["chapter_no"])
        for event in item_events:
            name = event["name"]
            if name not in tracked:
                continue
            holder = event["holder"]
            if event["action"] == "发动":
                prior, chapter = holders.get((name, holder), ("", 0))
                if prior != "获得":
                    message = (
                        f"{holder}的「{name}」已有发动记录（第{chapter}章）"
                        if prior == "发动" else f"未查到{holder}获得「{name}」的记录"
                    )
                    issues.append(dict(
                        severity="mid", kind="道具", message=message,
                        evidence=event["evidence"], fix="核对道具来源、转手和剩余次数",
                    ))
            if event["action"] in ("获得", "发动"):
                holders[(name, holder)] = (event["action"], no)

    return {**data, "issues": data["issues"] + issues}


def run(llm, db, pid, project, cfg, no, body, mode: str = "editor", *, draft_dir: str | Path | None = None):
    system, user = build_prompt(db, pid, project, cfg, no, body, mode=mode, draft_dir=draft_dir)
    result = validate(llm.json(system, user, task=f"review_{mode}"), body, mode=mode, chapter_no=no)
    return check_items(db, pid, project, no, body, result)
