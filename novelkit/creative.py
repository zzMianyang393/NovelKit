"""V2 creative loop: planning, independent review and bounded repair."""
from __future__ import annotations

import json
import uuid

from . import agents, craft_memory, prompts, review, scorer, story_state
from .db import text_digest
from .llm import LLMError, OpenAICompat
from .textutil import clean, word_count


class CreativeError(RuntimeError):
    pass


def enabled(cfg, llm):
    # Preserve the offline demo and custom adapters unless explicitly enabled.
    return bool(cfg.get("writing", {}).get("creative_v2", isinstance(llm, OpenAICompat)))


def _require_text(obj, keys):
    if not isinstance(obj, dict) or any(not isinstance(obj.get(k), str) or not obj[k].strip() for k in keys):
        raise CreativeError(f"创作返回缺少有效字段：{', '.join(keys)}")


def validate_plan(data):
    _require_text(data, ("selected_id", "rationale", "reader_expectation", "author_intent"))
    candidates = data.get("candidates")
    scenes = data.get("scenes")
    choices = data.get("character_choices")
    if not isinstance(candidates, list) or not 2 <= len(candidates) <= 3:
        raise CreativeError("剧情决策需要2至3个候选方案")
    for c in candidates:
        _require_text(c, ("id", "development", "consequence", "tradeoff"))
    ids = [c["id"] for c in candidates]
    if len(set(ids)) != len(ids) or data["selected_id"] not in ids:
        raise CreativeError("候选方案编号重复或未选择有效方案")
    if not isinstance(scenes, list) or not 1 <= len(scenes) <= 5:
        raise CreativeError("场景构思需要1至5个场景")
    for scene in scenes:
        _require_text(scene, ("pov", "goal", "choice", "consequence", "omit"))
    if not isinstance(choices, list) or not choices:
        raise CreativeError("缺少人物行动推演")
    for choice in choices:
        _require_text(choice, ("character", "knows", "goal", "choice", "cost"))
    return data


def plan(llm, ctx, extra=""):
    system = """你是小说剧情策划，不写正文。以作品定位、已经发生的事实、人物利益与本章大纲为约束。
提出2至3种实现本章目标的不同方案，不是换措辞。比较代价、读者期待与后续因果，选择一个。
保留明确的既定主线与伏笔；不得把大纲或人物猜测当成既成事实。允许调整场景和冲突实现方式。
按人物各自已知信息、目标和成本推演重要选择。人物不知道的事实不能影响其判断。
安排1至5个场景，明确视角、行动、后果、应省略的无价值描写。不要为了字数填充细节。
只返回JSON对象：candidates:[{id,development,consequence,tradeoff}], selected_id, rationale,
reader_expectation, author_intent, character_choices:[{character,knows,goal,choice,cost}],
scenes:[{pov,goal,choice,consequence,omit}]。所有字段均为非空字符串（列表及对象除外）。"""
    return validate_plan(llm.json(system, prompts.writer_user(ctx) + "\n\n【补充要求】\n" + extra, task="creative_plan"))


def guidance(data):
    selected = next(c for c in data["candidates"] if c["id"] == data["selected_id"])
    return json.dumps({"selected": selected, "rationale": data["rationale"],
                       "reader_expectation": data["reader_expectation"], "author_intent": data["author_intent"],
                       "character_choices": data["character_choices"], "scenes": data["scenes"]}, ensure_ascii=False)


def _audit(llm, db, pid, project, cfg, no, body, mode):
    system, user = review.build_prompt(db, pid, dict(project), cfg, no, body, mode=mode)
    data = llm.json(system, user, task=f"review_{mode}")
    if not isinstance(data, dict) or data.get("chapter_no") != no or data.get("text_hash") != text_digest(body):
        raise CreativeError(f"{mode}审稿未绑定当前章节与正文版本")
    data = review.validate(data, body, mode=mode, chapter_no=no)
    data = review.check_items(db, pid, dict(project), no, body, data)
    for issue in data["issues"]:
        _require_text(issue, ("severity", "kind", "message", "fix", "evidence"))
        if issue["severity"] not in ("high", "mid", "low") or issue["evidence"] not in body:
            raise CreativeError(f"{mode}审稿存在无效等级或非原文证据")
    return data


def assess(llm, db, pid, project, cfg, no, title, ctx, body, prev_texts):
    w = cfg.get("writing", {})
    static = scorer.score_chapter(f"# 第{no}章 {title}\n\n{body}", slug=project["slug"], chapter_no=no,
                                  outline=ctx["outline"], prev_texts=prev_texts, has_header=True)
    editor = _audit(llm, db, pid, project, cfg, no, body, "editor")
    reader = _audit(llm, db, pid, project, cfg, no, body, "reader")
    issues = [dict(i, source=mode) for mode, report in (("editor", editor), ("reader", reader)) for i in report["issues"]]
    blockers = [i for i in issues if i["severity"] == "high"]
    # Static stylistic deductions remain diagnostic; only the existing hard vetoes block.
    blockers += [dict(severity="high", kind="静态红线", message=v["message"], evidence="", fix=v["fix"], source="static")
                 for v in static["vetoes"]]
    for report, key, threshold, label in ((editor, "style", int(w.get("creative_min_style", 6)), "文风"),
                                           (reader, "willingness_to_continue", int(w.get("creative_min_reader", 7)), "追读意愿")):
        score = report[key]
        if not 0 <= threshold <= 10:
            raise CreativeError(f"{label}阈值必须在0至10之间")
        if score["score"] < threshold:
            _require_text(score, ("reason",))
            blockers.append(dict(severity="high", kind=label, message=f"{label} {score['score']}/10：{score['reason']}",
                                 evidence=score.get("evidence", ""), fix=score["reason"], source="quality"))
    # Explicit continuity findings cannot be lost simply because the generic issues list is empty.
    for item in editor.get("continuity_issues", []):
        blockers.append(dict(severity="high", kind="连贯性", message=item["detail"], evidence=item.get("evidence", ""),
                             fix="根据已确认前文修正矛盾", source="editor"))
    return dict(editor=editor, reader=reader, static=static, issues=issues, blockers=blockers)


def apply_edits(body, data):
    edits = data.get("edits") if isinstance(data, dict) else None
    if not isinstance(edits, list) or not 1 <= len(edits) <= 12:
        raise CreativeError("局部修订缺少有效 edits")
    spans = []
    for edit in edits:
        _require_text(edit, ("before",))
        before, after = edit["before"], edit.get("after")
        if not isinstance(after, str) or before == after or body.count(before) != 1:
            raise CreativeError("局部修订定位不唯一或没有变化")
        start = body.index(before)
        spans.append((start, start + len(before), after))
    spans.sort()
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
        raise CreativeError("局部修订范围重叠")
    for start, end, after in reversed(spans):
        body = body[:start] + after + body[end:]
    return body


def repair(llm, ctx, design, body, blockers, stream, extra=""):
    local_kinds = {"名称", "错别字", "用词", "标点", "语病", "AI味", "出戏"}
    local = all(i["kind"] in local_kinds and i.get("evidence") and body.count(i["evidence"]) == 1 for i in blockers)
    instructions = json.dumps(blockers, ensure_ascii=False)
    if local:
        data = llm.json("只修复列出的局部问题。返回JSON {edits:[{before,after}]}；before必须是正文唯一逐字片段，after可为空。不要修改无关内容。",
                        body + "\n\n问题：" + instructions, task="creative_patch")
        edits = data.get("edits") if isinstance(data, dict) else None
        if not isinstance(edits, list) or any(not isinstance(e, dict) or not isinstance(e.get("before"), str) or not any(i["evidence"] in e["before"] for i in blockers) for e in edits):
            raise CreativeError("局部修订超出已审核证据范围")
        return apply_edits(body, data), "local"
    user = prompts.writer_user(ctx) + "\n\n【补充要求】\n" + extra + "\n\n【创作决策】\n" + guidance(design) + "\n\n【当前稿】\n" + body + "\n\n【需修复问题】\n" + instructions
    revised = llm.text("根据原稿与证据解决根因。保留有效段落、人物选择和已确认的因果；必要时重构有问题的场景。不做无意义的全章同义改写。只返回完整正文。",
                       user, task="creative_repair", stream=stream)
    return clean(revised), "chapter"


def compose(db, pid, project, cfg, llm, no, title, ctx, prev_texts, stream=True, extra=""):
    """Candidate drafts and audit reports go to the local run_log, never to canon on failure."""
    run_id = uuid.uuid4().hex
    def record(stage, **data):
        with db.transaction():
            db.log(pid, "creative_v2", json.dumps(dict(run_id=run_id, chapter=no, stage=stage, **data), ensure_ascii=False))

    w = cfg.get("writing", {})
    try:
        retries = int(w.get("creative_max_repairs", 2))
        if not 0 <= retries <= 10:
            raise CreativeError("creative_max_repairs 必须在0至10之间")
        query = json.dumps(ctx.get("outline", {}), ensure_ascii=False) + " " + str(project.get("genre", ""))
        references = craft_memory.retrieve(db, pid, no, query, int(w.get("craft_case_limit", 4)), int(w.get("craft_context_chars", 2400)))
        extra += craft_memory.render(references)
        use_state = story_state.enabled(cfg, llm, "story_state_v2")
        prior = story_state.context(db, pid, no, ctx.get("outline", {}), int(w.get("story_context_chars", 3000))) if use_state else {"events": [], "beliefs": []}
        extra += story_state.render(prior)
        design = plan(llm, ctx, extra)
        record("planned", design=design, craft_ids=[r["id"] for r in references])
        print("[V2] 已完成剧情候选、人物行动与场景构思", flush=True)
        body = agents.write(llm, ctx, stream=stream, extra=extra + "\n\n【创作决策】\n" + guidance(design))
        seen = set()
        repaired_blockers = []
        for attempt in range(retries + 1):
            digest = text_digest(body)
            record("draft", attempt=attempt, text_hash=digest, body=body)
            if word_count(body) < 150 or digest in seen:
                raise CreativeError("候选正文过短或修订没有产生有效变化")
            seen.add(digest)
            report = assess(llm, db, pid, project, cfg, no, title, ctx, body, prev_texts)
            record("assessed", attempt=attempt, text_hash=digest, report=report)
            print(f"[V2] 第{attempt + 1}次验收，阻断问题 {len(report['blockers'])} 项", flush=True)
            if not report["blockers"]:
                if story_state.enabled(cfg, llm, "arc_review_v2") and no % story_state.arc_every(cfg) == 0:
                    story_state.arc_review(db, pid, dict(project), cfg, llm, no, (title, body))
                if use_state:
                    story_state.capture(db, pid, no, body, prior, llm)
                craft_memory.propose_repairs(db, pid, no, body, repaired_blockers, report["issues"])
                record("accepted", attempt=attempt, text_hash=digest)
                return body, report["issues"]
            if attempt >= retries or not w.get("auto_revise", True):
                raise CreativeError("语义验收未通过，已保留候选稿及报告，正式正文未保存")
            repaired_blockers.extend(report["blockers"])
            body, scope = repair(llm, ctx, design, body, report["blockers"], stream, extra)
            record("repaired", attempt=attempt, scope=scope, text_hash=text_digest(body))
        raise CreativeError("创作循环未完成")
    except (LLMError, ValueError, RuntimeError, TypeError, KeyError) as e:
        record("failed", error=str(e)[:1000])
        raise CreativeError(str(e)) from e
