"""V2 creative loop: planning, independent review and bounded repair."""
from __future__ import annotations

import json
import uuid

from . import agents, craft_memory, creative_competition, creative_policy, expectations, learning, progress_review, prompts, reader_experience, review, scene_engine, scorer, selling_point, story_state, workflow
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
    result = {"selected": selected, "rationale": data["rationale"],
              "reader_expectation": data["reader_expectation"], "author_intent": data["author_intent"],
              "character_choices": data["character_choices"], "scenes": data["scenes"]}
    for key in ("reader_beats", "selected_trial"):
        if key in data:
            result[key] = data[key]
    if "selected_trial" in result:
        result["trial_note"] = "试写是候选表达，不是已发生事实；保留有效表达和因果，可按全章自然衔接调整，勿重复粘贴。"
    return json.dumps(result, ensure_ascii=False)


def _audit(llm, db, pid, project, cfg, no, body, mode):
    system, user = review.build_prompt(db, pid, dict(project), cfg, no, body, mode=mode)
    data = llm.json(system, user, task=f"review_{mode}")
    if not isinstance(data, dict) or data.get("chapter_no") != no or data.get("text_hash") != text_digest(body):
        raise CreativeError(f"{mode}审稿未绑定当前章节与正文版本")
    data = review.validate(data, body, mode=mode, chapter_no=no)
    if mode == "reader" and review.story_quality_mode(cfg) != "off":
        try:
            data["story_quality"] = review.validate_story_quality(data, body)
        except ValueError as e:
            if review.story_quality_mode(cfg) == "gate":
                raise
            data["story_quality"] = dict(verdict="unavailable", reason=str(e))
    data = review.check_items(db, pid, dict(project), no, body, data)
    for issue in data["issues"]:
        _require_text(issue, ("severity", "kind", "message", "fix", "evidence"))
        if issue["severity"] not in ("high", "mid", "low") or issue["evidence"] not in body:
            raise CreativeError(f"{mode}审稿存在无效等级或非原文证据")
    return data


def minimum_words(w):
    value = w.get("creative_min_words", 0)
    if type(value) is not int or not 0 <= value <= 50000:
        raise CreativeError("creative_min_words 必须为0至50000的整数")
    return value


def assess(llm, db, pid, project, cfg, no, title, ctx, body, prev_texts):
    w = cfg.get("writing", {})
    static = scorer.score_chapter(f"# 第{no}章 {title}\n\n{body}", slug=project["slug"], chapter_no=no,
                                  outline=ctx["outline"], prev_texts=prev_texts, has_header=True)
    editor = _audit(llm, db, pid, project, cfg, no, body, "editor")
    reader = _audit(llm, db, pid, project, cfg, no, body, "reader")
    issues = [dict(i, source=mode) for mode, report in (("editor", editor), ("reader", reader)) for i in report["issues"]]
    blockers = [i for i in issues if i["severity"] == "high"]
    minimum = minimum_words(w)
    actual = word_count(body)
    if minimum and actual < minimum:
        blockers.append(dict(severity="high", kind="篇幅", message=f"正文{actual}字，低于{minimum}字下限",
                             evidence="", fix="增加有实际作用的行动、冲突后果或兑现，不复述和堆砌描写", source="quality"))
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
    result = dict(editor=editor, reader=reader, static=static, issues=issues, blockers=blockers)
    mode = review.story_quality_mode(cfg)
    if mode != "off":
        story = reader["story_quality"]
        literary = []
        kinds = {"scene": "场景", "replan": "故事构思", "uncertain": "故事待核验"}
        if story["verdict"] in kinds:
            literary.append(dict(severity="high", kind=kinds[story["verdict"]], message=story["reason"],
                                 evidence=story["evidence"], fix=story["fix"], source="story_quality",
                                 keep=story["keep"], verdict=story["verdict"]))
        result.update(story_quality=dict(mode=mode, diagnosis=story, findings=literary),
                      existing_blockers=list(blockers))
        if mode == "gate":
            blockers.extend(literary)
    return result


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


def repair(llm, ctx, design, body, blockers, stream, extra="", force_chapter=False):
    local_kinds = {"名称", "错别字", "用词", "标点", "语病", "AI味", "出戏"}
    local = not force_chapter and all(i["kind"] in local_kinds and i.get("evidence") and body.count(i["evidence"]) == 1 for i in blockers)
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


def compose(db, pid, project, cfg, llm, no, title, ctx, prev_texts, stream=True, extra="", resume=True):
    """Resume only version-matching checkpoints; rejected drafts never enter canon."""
    run_id = uuid.uuid4().hex
    checkpoint = None
    state = {}

    def record(stage, **data):
        with db.transaction():
            db.log(pid, "creative_v2", json.dumps(dict(run_id=run_id, chapter=no, stage=stage, **data), ensure_ascii=False))

    def persist(stage, **data):
        state.update(data, stage=stage, run_id=run_id)
        if checkpoint:
            checkpoint.save(state)

    w = cfg.get("writing", {})
    try:
        retries = int(w.get("creative_max_repairs", 2))
        if not 0 <= retries <= 10:
            raise CreativeError("creative_max_repairs 必须在0至10之间")
        minimum = minimum_words(w)
        if minimum:
            ctx = dict(ctx, min_words=minimum)
        effort = creative_policy.select(w, ctx.get("outline", {}), no)
        budgets = creative_policy.budgets(w, effort)
        situation = json.dumps(ctx.get("outline", {}), ensure_ascii=False)
        genre = str(project.get("genre", "") or "")
        query = situation + " " + genre
        references = craft_memory.retrieve(db, pid, no, query, int(w.get("craft_case_limit", 4)), budgets["craft_context_chars"],
                                           genre=genre, situation=situation)
        extra += craft_memory.render(references)
        use_state = story_state.enabled(cfg, llm, "story_state_v2")
        prior = story_state.context(db, pid, no, ctx.get("outline", {}), budgets["story_context_chars"]) if use_state else {"events": [], "beliefs": []}
        extra += story_state.render(prior)
        if story_state.enabled(cfg, llm, "expectation_ledger_v2"):
            extra += expectations.render(db, pid, no, budgets["expectation_context_chars"])
        feedback_items = learning.review_feedback(db, pid, no, w.get("review_feedback_chars", 1400)) if w.get("review_feedback_v2", False) else []
        extra += learning.render_feedback(feedback_items)
        points = selling_point.configured(w, project["slug"]) if w.get("reader_experience_v2", False) else []
        if points:
            extra += selling_point.render(db, pid, no, points, w.get("selling_point_context_chars", 1800))
        if effort["mode"] != "manual" or w.get("supplement_context_chars") is not None or effort["arbitration"]:
            extra += "\n\n【执行策略】\n" + json.dumps({"effort": effort, "supplement_budgets": budgets}, ensure_ascii=False)
        def generate(design, suffix="", initial=False, escalate=False):
            active = creative_policy.select({"creative_effort": "deep"}, ctx.get("outline", {}), no) if escalate else effort
            instruction = extra + "\n\n【创作决策】\n" + guidance(design) + suffix
            if not (active["scenes"] or active["decisions"] or active["arbitration"]):
                return agents.write(llm, ctx, stream=stream, extra=instruction), []
            return scene_engine.generate(llm, ctx, design, prior, instruction, decisions=active["decisions"] or active["arbitration"], scenes=active["scenes"],
                                         arbitration=active["arbitration"], progress=state.get("scene_progress") if initial else None,
                                         save=(lambda progress: persist("planned", scene_progress=progress)) if initial else (lambda progress: None), stream=stream)
        if resume and workflow.enabled(cfg, llm, "checkpoint_v2"):
            checkpoint = workflow.Checkpoint(db, pid, no, workflow.fingerprint(db, pid, no, title, ctx, cfg, llm, extra))
            state = checkpoint.load()
            if state and state.get("stage") != "closed":
                run_id = state["run_id"]
                print(f"[V2] 从 {state['stage']} 检查点恢复第{no}章", flush=True)
            else:
                state = {}
        if state.get("stage") == "accepted":
            return state["body"], state["report"]["issues"]
        competition = bool(w.get("creative_competition_v2", False))
        trials = bool(w.get("creative_trial_v2", True))
        if not state or state.get("stage") == "competing":
            if competition:
                design, trace = creative_competition.run(llm, ctx, extra, trials=trials,
                    progress=state.get("competition_progress"), save=lambda p: persist("competing", competition_progress=p))
                record("competition", trace=trace)
            else:
                design = plan(llm, ctx, extra)
            record("planned", design=design, craft_ids=[r["id"] for r in references], effort=effort, supplement_budgets=budgets, review_feedback=feedback_items)
            persist("planned", design=design, attempt=0, seen=[], repaired_blockers=[])
            print("[V2] 已完成剧情候选、人物行动与场景构思", flush=True)
        if state["stage"] == "planned":
            body, sections = generate(state["design"], initial=True)
            persist("draft", body=body, sections=sections)
            record("draft", attempt=0, text_hash=text_digest(body), body=body)
        while state["attempt"] <= retries:
            body, attempt = state["body"], state["attempt"]
            digest = text_digest(body)
            if state["stage"] == "draft":
                if word_count(body) < 150 or digest in state["seen"]:
                    raise CreativeError("候选正文过短或修订没有产生有效变化")
                report = assess(llm, db, pid, project, cfg, no, title, ctx, body, prev_texts)
                if effort["style"] or state.get("escalated", False):
                    report["style_drift"] = scene_engine.style_audit(llm, body, references, prev_texts)
                persist("assessed", report=report, seen=state["seen"] + [digest])
                record("assessed", attempt=attempt, text_hash=digest, report=report)
            else:
                report = state["report"]
            print(f"[V2] 第{attempt + 1}次验收，阻断问题 {len(report['blockers'])} 项", flush=True)
            if not report["blockers"] and story_state.enabled(cfg, llm, "arc_review_v2") and no % story_state.arc_every(cfg) == 0:
                try:
                    story_state.arc_review(db, pid, dict(project), cfg, llm, no, (title, body))
                except story_state.ArcBlocked as e:
                    high = [i for i in e.report["issues"] if i["severity"] == "high"]
                    if not workflow.enabled(cfg, llm, "creative_replan_v2") or any(i["chapter"] != no for i in high):
                        raise
                    report = dict(report, blockers=[dict(i, source="arc") for i in high])
                    persist("assessed", report=report)
                    record("arc_rejected", attempt=attempt, report=e.report)
            if not report["blockers"]:
                if w.get("progress_review_v2", False) and "progress_review" not in report:
                    diagnostic = progress_review.audit(db, pid, no, body, feedback_items, llm)
                    report = dict(report, progress_review=diagnostic)
                    persist("assessed", report=report)
                    record("progress_review", attempt=attempt, text_hash=digest, report=diagnostic)
                if w.get("reader_experience_v2", False) and "reader_experience" not in report:
                    experience = reader_experience.audit(db,pid,no,body,project,state["design"],points,llm,
                        observed=state.get("experience_read") if state.get("experience_attempt")==attempt else None,
                        save=lambda observed: persist("assessed",experience_read=observed,experience_attempt=attempt))
                    report = dict(report,reader_experience=experience)
                    persist("assessed",report=report)
                    record("reader_experience",attempt=attempt,text_hash=digest,report=experience)
                if use_state:
                    story_state.capture(db, pid, no, body, prior, llm)
                craft_memory.propose_repairs(db, pid, no, body, state["repaired_blockers"], report["issues"])
                persist("accepted")
                record("accepted", attempt=attempt, text_hash=digest)
                return body, report["issues"]
            if attempt >= retries or not w.get("auto_revise", True):
                raise CreativeError("语义验收未通过，已保留候选稿及报告，正式正文未保存")
            blockers = report["blockers"]
            design = state["design"]
            if any(i.get("source") == "story_quality" and i.get("verdict") == "uncertain" for i in blockers):
                raise CreativeError("故事质量证据不足，保留候选稿待复核，不自动润色")
            if any(i.get("source") == "story_quality" and i.get("verdict") == "replan" for i in blockers) and not workflow.enabled(cfg, llm, "creative_replan_v2"):
                raise CreativeError("故事构思需重做，未启用剧情重构，不以润色替代")
            repeated = learning.repeat_diagnosis(state["repaired_blockers"], blockers) if workflow.enabled(cfg, llm, "failure_reflection_v2") else []
            reflection = "\n\n【重复失败：不要重复前次无效修法，重新检查原因】\n" + json.dumps(repeated, ensure_ascii=False) if repeated else ""
            if repeated:
                record("repeat_diagnosis", attempt=attempt, repeated=repeated)
            structural = {"剧情", "逻辑", "重复", "节奏", "连贯性", "追读意愿", "剧情停滞", "人物", "人物动机", "主线", "故事构思"}
            if workflow.enabled(cfg, llm, "creative_replan_v2") and any(i["kind"] in structural or i.get("source") == "arc" for i in blockers):
                feedback = json.dumps({"failed_design": design, "blockers": blockers, "repeated": repeated}, ensure_ascii=False)
                replan_extra = extra + "\n\n【失败方案与证据：必须改变导致失败的情节选择】\n" + feedback
                if competition:
                    design, trace = creative_competition.run(llm, ctx, replan_extra, trials=trials)
                    record("competition_replan", attempt=attempt, trace=trace)
                else:
                    design = plan(llm, ctx, replan_extra)
                if guidance(design) == guidance(state["design"]):
                    raise CreativeError("剧情重构没有产生新方案")
                if any(i.get("kind") == "故事构思" for i in blockers):
                    from .story_competition import normalized
                    def event_signature(d):
                        selected = next(c for c in d["candidates"] if c["id"] == d["selected_id"])
                        return tuple(normalized(selected[k]) for k in ("development", "consequence"))
                    if event_signature(design) == event_signature(state["design"]):
                        raise CreativeError("故事构思重构没有改变所选事件或后果")
                escalate = w.get("creative_effort") == "adaptive" and effort["mode"] == "standard"
                body, sections = generate(design, "\n\n【必须解决的问题】\n" + feedback, escalate=escalate)
                if escalate:
                    state["escalated"] = True
                    record("effort_escalated", attempt=attempt, reason="常规章节结构性失败")
                scope = "replan"
            else:
                sections = state.get("sections", [])
                idx = scene_engine.repair_target(body, sections, blockers) if sections and not repeated else None
                if idx is not None:
                    body, sections = scene_engine.rewrite(llm, ctx, extra, design, sections, idx, blockers, stream)
                    scope = "scene"
                else:
                    body, scope = repair(llm, ctx, design, body, blockers, stream, extra + reflection, force_chapter=bool(repeated))
                    sections = []
            persist("draft", design=design, body=body, sections=sections, attempt=attempt+1, repaired_blockers=state["repaired_blockers"] + blockers)
            record("repaired", attempt=attempt, scope=scope, text_hash=text_digest(body))
            record("draft", attempt=attempt+1, text_hash=text_digest(body), body=body)
        raise CreativeError("创作循环未完成")
    except (LLMError, TimeoutError) as e:
        # Service interruption is retryable; retain last completed stage.
        record("failed", error=str(e)[:1000])
        raise CreativeError(str(e)) from e
    except (ValueError, RuntimeError, TypeError, KeyError) as e:
        if checkpoint:
            persist("closed")
        record("failed", error=str(e)[:1000])
        raise CreativeError(str(e)) from e
