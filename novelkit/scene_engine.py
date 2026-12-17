"""Optional isolated character decisions and checkpointed scene composition."""
from __future__ import annotations

import json

from . import prompts
from .textutil import clean, word_count
from .workflow import digest


def _text(obj, keys):
    if not isinstance(obj, dict) or any(not isinstance(obj.get(k), str) or not 1 <= len(obj[k].strip()) <= 500 for k in keys):
        raise ValueError("人物决策字段不合法：" + ", ".join(keys))


def decide(llm, choice, prior):
    name = choice["character"]
    # Do not expose objective events, other characters' beliefs or the chosen plot.
    beliefs = [{"id": str(i), **{k: b[k] for k in ("topic", "claim", "status")}}
               for i, b in enumerate(prior["beliefs"], 1) if b["character"] == name]
    payload = {"character": name, "proposed_goal": choice["goal"], "beliefs": beliefs}
    system = """仅以该人物的视角独立推演行动。proposed_goal是策划目标而非已确认事实；beliefs是已记录认知，不等于全部已知信息。不能把听说、猜测、误解当成确证；缺失记录时保留不确定性，不凭空获取线索。比较2至3个具体行动及代价，选一个。返回JSON：character,options:[{id,action,reason,cost,belief_ids}],selected_id,uncertainty。belief_ids仅引用输入编号，可为空。"""
    data = llm.json(system, json.dumps(payload, ensure_ascii=False), task="character_decision")
    _text(data, ("character", "selected_id", "uncertainty"))
    options = data.get("options")
    if data["character"] != name or not isinstance(options, list) or not 2 <= len(options) <= 3:
        raise ValueError("人物身份或候选行动无效")
    valid = {b["id"] for b in beliefs}
    ids = set()
    for item in options:
        _text(item, ("id", "action", "reason", "cost"))
        refs = item.get("belief_ids")
        if item["id"] in ids or not isinstance(refs, list) or any(not isinstance(r, str) or r not in valid for r in refs):
            raise ValueError("人物行动引用未知认知或重复编号")
        ids.add(item["id"])
    if data["selected_id"] not in ids:
        raise ValueError("人物未选择有效行动")
    return data


def arbitrate(llm, design, decisions):
    """Author-level coordination; never modify the individual decision records."""
    if len(decisions) < 2:
        return None
    selected = {d["character"]: d["selected_id"] for d in decisions}
    basis = digest([design, decisions])
    payload = {"basis": basis, "scenes": design["scenes"], "decisions": decisions}
    system = """你是剧情冲突仲裁者。协调独立行动产生的利益冲突，而非让人物服从主角或强行达成策划目标。必须保留各人物已选择的行动作为起点；若行动不能同时成功，描述实际碰撞、代价、结果及仍然未知的信息。不把他人的认知直接转移给人物，不添加已发生事实。只返回JSON：basis（照抄），actions:[{character,option_id,outcome,cost}], resolution, uncertainty。actions必须完整覆盖所有输入人物且option_id等于其selected_id；所有描述非空。"""
    result = llm.json(system, json.dumps(payload, ensure_ascii=False), task="character_arbitration")
    _text(result, ("basis", "resolution", "uncertainty"))
    actions = result.get("actions")
    if result["basis"] != basis or not isinstance(actions, list) or len(actions) != len(selected):
        raise ValueError("人物仲裁版本或行动列表无效")
    seen = set()
    for action in actions:
        _text(action, ("character", "option_id", "outcome", "cost"))
        name = action["character"]
        if name in seen or name not in selected or action["option_id"] != selected[name]:
            raise ValueError("人物仲裁擅自改变行动或人物身份")
        seen.add(name)
    return result


def join(scenes):
    return "\n\n".join(scenes)


def generate(llm, ctx, design, prior, extra, *, decisions=False, scenes=False, arbitration=False, progress=None, save=lambda p: None, stream=True):
    """Save each completed decision/scene; a retry can resume exact progress."""
    progress = dict(progress or {})
    key = digest([design, prior, extra, decisions, scenes, arbitration])
    if progress.get("key") != key:
        progress = {"key": key, "decisions": [], "scenes": []}
    if decisions:
        choices = list({c["character"]: c for c in design["character_choices"]}.values())[:4]
        for choice in choices[len(progress["decisions"]):]:
            progress["decisions"].append(decide(llm, choice, prior))
            save(progress)
    decision_text = "\n\n【独立人物行动候选（非既成事实）】\n" + json.dumps(progress["decisions"], ensure_ascii=False) if progress["decisions"] else ""
    if arbitration and len(progress["decisions"]) >= 2:
        if "arbitration" not in progress:
            progress["arbitration"] = arbitrate(llm, design, progress["decisions"])
            save(progress)
        decision_text += "\n\n【作者层行动冲突协调（非既成事实）】\n" + json.dumps(progress["arbitration"], ensure_ascii=False)
    if not scenes:
        from . import agents
        return agents.write(llm, ctx, stream=stream, extra=extra + decision_text), []
    count = len(design["scenes"])
    target = max(150, int(ctx.get("words", 3000)) // count)
    for idx in range(len(progress["scenes"]), count):
        payload = {"scene": design["scenes"][idx], "index": idx + 1, "count": count, "target_words": target,
                   "previous_scenes": join(progress["scenes"]), "next_scene": design["scenes"][idx + 1] if idx + 1 < count else None}
        system = """你是小说作者。仅输出当前场景的正文，不写标题、分场编号、提纲、总结。遵循作品视角与人物认知，不让人物知道未获得的信息。结合独立人物选择，若与原策划冲突，在可行范围内通过利益冲突与当场信息自然解决。与已写场景自然衔接，不复述前文，不抢写下一场景，不为凑字数堆细节。最后一个场景承担章末收束或钩子，其余场景不必强行制造悬念。"""
        user = prompts.writer_user(ctx) + extra + decision_text + "\n\n【本场任务】\n" + json.dumps(payload, ensure_ascii=False)
        body = clean(llm.text(system, user, task="scene_write", stream=stream))
        if word_count(body) < 40 or body in progress["scenes"]:
            raise ValueError("场景正文过短或完全重复")
        progress["scenes"].append(body)
        save(progress)
    return join(progress["scenes"]), list(progress["scenes"])


def repair_target(body, scenes, blockers):
    if not scenes or join(scenes) != body or not blockers:
        return None
    indices = set()
    for issue in blockers:
        quote = issue.get("evidence", "")
        if issue.get("source") in ("static", "quality", "arc") or issue.get("kind") not in ("对白", "场景", "描写", "情绪", "文风", "语言", "潜台词") or not quote or body.count(quote) != 1:
            return None
        matches = [i for i, s in enumerate(scenes) if quote in s]
        if len(matches) != 1:
            return None
        indices.add(matches[0])
    return next(iter(indices)) if len(indices) == 1 else None


def rewrite(llm, ctx, extra, design, scenes, idx, blockers, stream):
    payload = {"scene": design["scenes"][idx], "current": scenes[idx], "previous": scenes[idx - 1] if idx else "", "next": scenes[idx + 1] if idx + 1 < len(scenes) else "", "issues": blockers}
    system = "只重写指定场景，保持相邻场景的因果、人物状态和转场不变。解决列出的证据问题，不输出其他场景或标题。"
    result = clean(llm.text(system, prompts.writer_user(ctx) + extra + "\n\n" + json.dumps(payload, ensure_ascii=False), task="scene_repair", stream=stream))
    if word_count(result) < 40 or result in scenes:
        raise ValueError("场景修复无效或重复")
    updated = list(scenes)
    updated[idx] = result
    return join(updated), updated


def style_audit(llm, body, references, prev_texts):
    """Semantic comparison against an approved profile, diagnostic only."""
    from .db import text_digest
    from .llm import LLMError
    profile = next((r for r in references if r["kind"] == "profile"), None)
    if not profile:
        return {"status": "skipped", "reason": "没有进入上下文的已批准作者档案"}
    history = [{"chapter": no, "excerpt": text[:700] + "\n…\n" + text[-700:] if len(text) > 1400 else text}
               for no, text in prev_texts[-3:]]
    payload = {"text_hash": text_digest(body), "reference_hash": digest([profile, history]), "profile": profile, "previous": history, "body": body}
    system = """你是独立文风编辑。对照已批准作者档案与最近章节节选，判断是否存在具体的文风偏移。区分因人物视角、场景目的或节奏变化产生的合理差异。不是AI检测器，不按句长或词频判定。返回JSON：text_hash,reference_hash（照抄）,status（consistent/drift/uncertain）,reason,findings:[{dimension,evidence,reason}]。dimension只能是narrative_distance,information_selection,dialogue,emotion,pacing,voice；evidence为当前正文逐字引文。drift至少一条证据，不确定就明示。"""
    try:
        data = llm.json(system, json.dumps(payload, ensure_ascii=False), task="style_drift")
        _text(data, ("status", "reason"))
        if data.get("text_hash") != payload["text_hash"] or data.get("reference_hash") != payload["reference_hash"] or data["status"] not in ("consistent", "drift", "uncertain"):
            raise ValueError("文风报告版本或状态无效")
        findings = data.get("findings")
        from .craft_memory import PROFILE_FIELDS
        if not isinstance(findings, list) or len(findings) > 6 or (data["status"] == "drift" and not findings):
            raise ValueError("文风证据列表无效")
        for item in findings:
            _text(item, ("dimension", "evidence", "reason"))
            if item["dimension"] not in PROFILE_FIELDS or len(item["evidence"].strip()) < 4 or item["evidence"] not in body:
                raise ValueError("文风证据无效")
        return data
    except (LLMError, TimeoutError, ValueError, TypeError, KeyError) as exc:
        return {"status": "unavailable", "reason": type(exc).__name__}
