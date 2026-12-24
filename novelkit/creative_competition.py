"""Optional creative competition: different pitches, blind selection and actual scene trials."""
from __future__ import annotations

import json
import unicodedata

from . import prompts
from .textutil import clean, word_count
from .workflow import digest

PITCH_FIELDS = ("id", "development", "consequence", "tradeoff", "mechanism", "appeal", "payoff", "future")


def _strings(row, fields, limit=600):
    if not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not 1 <= len(row[k].strip()) <= limit for k in fields):
        raise ValueError("创意竞争字段无效：" + ",".join(fields))


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def pitches(llm, context):
    system = """你是网文创意作者，不负责打分。依据已确认前文与本章目标，提出三个真正不同的戏剧方向，区别在于谁主动改变局面、用什么方式破局、读者获得什么体验，而非同一套路换道具。至少探索一种不依赖主角惯用解法的方向。发挥本书核心卖点但不强行扩张能力，不更改既定事实。给出具体收益或代价及后续空间。只返回JSON：{pitches:[{id,development,consequence,tradeoff,mechanism,appeal,payoff,future}]}，各字段非空。"""
    data = llm.json(system, context, task="creative_diverge")
    rows = data.get("pitches") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) != 3:
        raise ValueError("必须提出三个创意候选")
    for row in rows:
        _strings(row, PITCH_FIELDS)
    for key in ("id", "development", "mechanism"):
        values = ["".join(c for c in unicodedata.normalize("NFKC", r[key]).casefold() if c.isalnum()) for r in rows]
        if not all(values) or len(set(values)) != len(rows):
            raise ValueError("创意候选编号或核心解法重复")
    return [{k: row[k] for k in PITCH_FIELDS} for row in rows]


def _blind(rows):
    ordered = sorted(rows, key=lambda r: digest({k: v for k, v in r.items() if k != "id"}))
    mapping = {chr(65+i): row for i, row in enumerate(ordered)}
    public = {label: {k: v for k, v in row.items() if k != "id"} for label, row in mapping.items()}
    return mapping, public


def choose_pitch(llm, context, rows):
    mapping, public = _blind(rows)
    basis = digest([context, public])
    system = """你是小说选稿编辑，不是创意提案者。比较匿名提案的阅读价值，合理性只是前置约束。关注主角主动性、核心卖点兑现、情绪价值、新鲜感和后续潜力，尤其避免安全但平淡的选择。逐项指出最有价值的具体事件及最大风险；只在不违背已确认事实的候选中选一个。返回JSON：basis（照抄）, assessments:[{label,feasible,appeal,risk}], winner（匿名标签）, reason。feasible为布尔值；所有候选必须覆盖。"""
    data = llm.json(system, _json(dict(basis=basis, context=context, candidates=public)), task="creative_select")
    _strings(data, ("basis", "winner", "reason"))
    if data["basis"] != basis or data["winner"] not in mapping or not isinstance(data.get("assessments"), list) or len(data["assessments"]) != len(mapping):
        raise ValueError("剧情竞争报告版本或数量无效")
    seen = set()
    for row in data["assessments"]:
        _strings(row, ("label", "appeal", "risk"))
        if row["label"] not in mapping or row["label"] in seen or type(row.get("feasible")) is not bool:
            raise ValueError("候选评价编号或可行性无效")
        seen.add(row["label"])
    if not next(r["feasible"] for r in data["assessments"] if r["label"] == data["winner"]):
        raise ValueError("不得选中不可行剧情")
    return {"selected_id": mapping[data["winner"]]["id"], "labels": {k: v["id"] for k, v in mapping.items()}, "report": data}


def expand(llm, context, rows, selection):
    selected = next(r for r in rows if r["id"] == selection["selected_id"])
    basis = digest([context, selected])
    system = """把已胜出的创意扩展成可写章节，不重新选择剧情。核心卖点要产生可感的收益、损失、机会或选择；不强制每章升级打脸。安排1至5个场景和人物各自的认知、目标、行动、代价。用2至4个具体情绪意图说明何处建立期待、何处变化、何处兑现或留待以后；不套固定曲线。选择最关键的场景，提供两个不同的呈现方式（例如对白试探与行动选择），保持同一情节事实、结局和人物动机，不写正文。返回JSON：basis（照抄）,rationale,reader_expectation,author_intent,character_choices:[{character,knows,goal,choice,cost}],scenes:[{pov,goal,choice,consequence,omit}],reader_beats:[{scene,emotion,trigger}],trial_scene（从1开始的整数）,approaches:[两个非空字符串]。"""
    data = llm.json(system, _json(dict(basis=basis, context=context, selected=selected)), task="creative_expand")
    if not isinstance(data, dict) or data.get("basis") != basis:
        raise ValueError("扩展策划未绑定胜出创意")
    design = {k: data.get(k) for k in ("rationale", "reader_expectation", "author_intent", "character_choices", "scenes")}
    design.update(candidates=rows, selected_id=selected["id"])
    from .creative import validate_plan
    validate_plan(design)
    beats, idx, approaches = data.get("reader_beats"), data.get("trial_scene"), data.get("approaches")
    if not isinstance(beats, list) or not 2 <= len(beats) <= 4 or type(idx) is not int or not 1 <= idx <= len(design["scenes"]) or not isinstance(approaches, list) or len(approaches) != 2 or any(not isinstance(a, str) or not 1 <= len(a.strip()) <= 300 for a in approaches) or approaches[0].strip() == approaches[1].strip():
        raise ValueError("读者体验或试写方案无效")
    for b in beats:
        _strings(b, ("emotion", "trigger"))
        if type(b.get("scene")) is not int or not 1 <= b["scene"] <= len(design["scenes"]):
            raise ValueError("情绪意图场景越界")
    design["reader_beats"] = beats
    return {"design": design, "trial_scene": idx, "approaches": approaches}


def trial(llm, context, expansion, index):
    d = expansion["design"]
    payload = dict(context=context, scene=d["scenes"][expansion["trial_scene"]-1], approach=expansion["approaches"][index], reader_beats=d["reader_beats"])
    system = "只写指定关键场景的连续小说正文片段，300至500字。不写标题或解释。按照指定表达方式，保持场景行动、结果和人物认知不变；不为了惊喜发明设定。体现真正的动作、对白和阅读张力。"
    body = clean(llm.text(system, _json(payload), task="creative_trial", stream=False))
    if not 200 <= word_count(body) <= 650:
        raise ValueError("场景试写长度不在200至650字容许范围")
    return body


def choose_trial(llm, context, expansion, texts):
    if len(texts) != 2 or texts[0] == texts[1]:
        raise ValueError("需要两份不同试写")
    mapping, public = _blind([dict(id=str(i), body=t) for i, t in enumerate(texts)])
    basis = digest([context, expansion["trial_scene"], public])
    system = """匿名比较两个同一关键场景的实际正文片段，忽略作者身份、提案来源和长度细微差异。优先保持已知事实与人物行为，再比较阅读张力、人物声音、语言取舍及情绪效果。明确各自优劣，不靠绝对分数。返回JSON：basis（照抄）,winner（A/B/tie）,reason,findings:[{label,evidence,reason}]。每篇至少一处逐字引文，必须覆盖A/B。若确实无法区分则tie。"""
    p = dict(basis=basis, context=context, scene=expansion["design"]["scenes"][expansion["trial_scene"]-1], samples=public)
    data = llm.json(system, _json(p), task="creative_trial_select")
    _strings(data, ("basis", "winner", "reason"))
    if data["basis"] != basis or data["winner"] not in ("A", "B", "tie") or not isinstance(data.get("findings"), list) or len(data["findings"]) != 2:
        raise ValueError("场景比较报告无效")
    seen = set()
    for row in data["findings"]:
        _strings(row, ("label", "evidence", "reason"))
        label = row["label"]
        if label not in mapping or label in seen or len(row["evidence"].strip()) < 4 or row["evidence"] not in mapping[label]["body"]:
            raise ValueError("场景比较缺少双方真实引文")
        seen.add(label)
    winner = "A" if data["winner"] == "tie" else data["winner"]
    return {"selected_index": int(mapping[winner]["id"]), "labels": {k: v["id"] for k, v in mapping.items()}, "report": data}


def run(llm, ctx, extra, *, trials=True, progress=None, save=lambda p: None):
    context = prompts.writer_user(ctx) + extra
    key = digest(["creative-competition-v1", context, trials])
    p = dict(progress or {})
    if p.get("key") != key:
        p = {"key": key, "trials": []}
    for field, build in (("pitches", lambda: pitches(llm, context)),
                         ("selection", lambda: choose_pitch(llm, context, p["pitches"])),
                         ("expansion", lambda: expand(llm, context, p["pitches"], p["selection"]))):
        if field not in p:
            p[field] = build()
            save(p)
    if trials:
        for i in range(len(p["trials"]), 2):
            p["trials"].append(trial(llm, context, p["expansion"], i))
            save(p)
        if "trial_selection" not in p:
            p["trial_selection"] = choose_trial(llm, context, p["expansion"], p["trials"])
            save(p)
    design = dict(p["expansion"]["design"])
    if trials:
        i = p["trial_selection"]["selected_index"]
        design["selected_trial"] = {"scene": p["expansion"]["trial_scene"], "approach": p["expansion"]["approaches"][i], "body": p["trials"][i]}
    return design, p
