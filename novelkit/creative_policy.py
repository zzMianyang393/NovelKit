"""Deterministic, opt-in creative effort and supplementary context allocation."""
from __future__ import annotations


def select(w, outline, no):
    mode = w.get("creative_effort", "manual")
    if mode not in ("manual", "standard", "deep", "adaptive"):
        raise ValueError("creative_effort 必须为 manual/standard/deep/adaptive")
    if mode == "manual":
        return {"mode": mode, "reason": "沿用独立功能开关",
                "scenes": bool(w.get("scene_write_v2", False)),
                "decisions": bool(w.get("character_decision_v2", False)),
                "arbitration": bool(w.get("character_arbitration_v2", False)),
                "style": bool(w.get("style_drift_v2", False))}
    reason = "显式指定"
    if mode == "adaptive":
        every = w.get("arc_review_every", 5)
        if type(every) is not int or not 2 <= every <= 10:
            raise ValueError("arc_review_every 必须为2至10之间的整数")
        importance = outline.get("importance")
        people = outline.get("characters", [])
        if no <= 3:
            mode, reason = "deep", "开篇前三章"
        elif no % every == 0:
            mode, reason = "deep", "阶段边界"
        elif outline.get("foreshadow_payoff"):
            mode, reason = "deep", "计划推进或兑现伏笔"
        elif importance in ("high", "climax", "关键", "高潮", 4, 5):
            mode, reason = "deep", "显式重要章节"
        elif isinstance(people, list) and len(people) >= 4:
            mode, reason = "deep", "多人物冲突候选"
        else:
            mode, reason = "standard", "常规章节"
    deep = mode == "deep"
    return {"mode": mode, "reason": reason, "scenes": deep, "decisions": deep,
            "arbitration": deep, "style": deep}


def budgets(w, effort):
    """Allocate only optional craft, cognition and expectation data, not the main context."""
    keys = ("craft_context_chars", "story_context_chars", "expectation_context_chars")
    defaults = (2400, 3000, 2400)
    maxima = (8000, 12000, 8000)
    caps = [w.get(k, d) for k, d in zip(keys, defaults)]
    if any(type(v) is not int or not 0 <= v <= m for v, m in zip(caps, maxima)):
        raise ValueError("补充上下文各项字符预算无效")
    total = w.get("supplement_context_chars")
    if total is None:
        if effort["mode"] == "manual":
            return dict(zip(keys, caps))
        total = 4500 if effort["mode"] == "standard" else sum(caps)
    if type(total) is not int or not 0 <= total <= 28000:
        raise ValueError("supplement_context_chars 必须为0至28000之间的整数")
    # Reserve cognition first, then expectations, then craft, redistributing unused caps.
    weights = (25, 45, 30) if effort["mode"] == "standard" else (30, 40, 30)
    available = min(total, sum(caps))
    result = [min(cap, available * weight // 100) for cap, weight in zip(caps, weights)]
    left = available - sum(result)
    for i in (1, 2, 0):
        delta = min(left, caps[i] - result[i])
        result[i] += delta
        left -= delta
    return dict(zip(keys, result))
