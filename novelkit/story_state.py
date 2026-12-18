"""Version-bound character knowledge, causal events and five-chapter review gates."""
from __future__ import annotations

import json

from . import expectations
from .workflow import digest
from .db import text_digest
from .llm import OpenAICompat


class StoryError(ValueError):
    pass


class ArcBlocked(StoryError):
    def __init__(self, message, report):
        super().__init__(message)
        self.report = report


def enabled(cfg, llm, key):
    return bool(cfg.get("writing", {}).get(key, isinstance(llm, OpenAICompat)))


def _log(db, pid, action, data):
    with db.transaction():
        db.log(pid, action, json.dumps(data, ensure_ascii=False))


def _records(db, pid, action):
    for row in db.q("SELECT detail FROM run_log WHERE project_id=? AND action=? ORDER BY id DESC", (pid, action)):
        yield json.loads(row["detail"])


def _fields(item, keys):
    if not isinstance(item, dict) or any(not isinstance(item.get(k), str) or not item[k].strip() or len(item[k]) > 500 for k in keys):
        raise StoryError("无效字段：" + ", ".join(keys))


def _quote(item, body):
    _fields(item, ("evidence",))
    if item["evidence"] not in body or len(item["evidence"].strip()) < 4:
        raise StoryError("证据不是对应章节的逐字原文")


def _event_version(event):
    return digest({k: v for k, v in event.items() if k != "evidence"})


def _prior_versions(db, pid, no):
    return {str(r["no"]): text_digest(r["text"]) for r in db.q(
        "SELECT no,text FROM chapter WHERE project_id=? AND no<? AND trim(text)<>''", (pid, no))}


def _prefix_step(previous, no, body_hash):
    return digest([previous, int(no), body_hash])


def _prefix_digest(versions):
    result = digest("story-prefix-v1")
    for no, h in sorted(versions.items(), key=lambda item: int(item[0])):
        result = _prefix_step(result, no, h)
    return result


def prior_matches(row, versions):
    """New compact version chain; retain the original exact legacy check."""
    if "prior_digest" in row:
        return row["prior_digest"] == _prefix_digest(versions)
    return row.get("prior_versions") == versions


def history(db, pid, no):
    """Only version-matching prior snapshots; missing data is not evidence of ignorance."""
    current = {int(r["no"]): text_digest(r["text"]) for r in db.q(
        "SELECT no,text FROM chapter WHERE project_id=? AND no<? AND trim(text)<>''", (pid, no))}
    selected = {}
    for row in _records(db, pid, "story_state_v2"):
        ch = row["chapter"]
        if ch not in selected and current.get(ch) == row["text_hash"]:
            selected[ch] = row
    events, beliefs = {}, {}
    prefix = digest("story-prefix-v1")
    for ch, body_hash in sorted(current.items()):
        row = selected.get(ch)
        before = prefix
        prefix = _prefix_step(prefix, ch, body_hash)
        if row is None:
            continue
        if "prior_digest" in row:
            if row["prior_digest"] != before:
                continue
        elif "prior_versions" in row and row["prior_versions"] != {str(k): v for k, v in current.items() if k < ch}:
            continue
        # Dropping a changed source also drops its dependent edges, not just its text.
        deps = row.get("dependencies", {})
        def valid(ref):
            return ref in events and (ref not in deps or deps[ref] == _event_version(events[ref]))
        for event in row["events"]:
            if all(valid(c) for c in event["causes"]):
                events[event["id"]] = event
        for belief in row["beliefs"]:
            if valid(belief["event_id"]):
                beliefs[(belief["character"], belief["topic"])] = belief
    return {"events": list(events.values()), "beliefs": list(beliefs.values())}


def context(db, pid, no, outline, budget=3000):
    if not 0 <= budget <= 12000:
        raise StoryError("story_context_chars 超出范围")
    prior = history(db, pid, no)
    query = json.dumps(outline, ensure_ascii=False)
    beliefs = sorted(prior["beliefs"], key=lambda b: (b["character"] in query, b["topic"] in query), reverse=True)
    events = list(reversed(prior["events"]))
    # Reserve space for both kinds of evidence before spending spare budget.
    # Keep the original ranking within each kind and return the same schema.
    # A long list of beliefs must not starve all causal events (or vice versa).
    ranked = {key: [{k: v for k, v in item.items() if k != "evidence"} for item in items]
              for key, items in (("beliefs", beliefs), ("events", events))}
    chosen = {"beliefs": [], "events": []}
    remaining = max(0, budget - len(json.dumps(chosen, ensure_ascii=False)))
    selected = {key: set() for key in chosen}
    sizes = {key: [len(json.dumps(item, ensure_ascii=False)) for item in items]
             for key, items in ranked.items()}

    def fill(key, allowance):
        nonlocal remaining
        for i, size in enumerate(sizes[key]):
            if i in selected[key]:
                continue
            cost = size + (2 if selected[key] else 0)  # JSON list separator
            if cost <= allowance and cost <= remaining:
                selected[key].add(i)
                allowance -= cost
                remaining -= cost

    share = remaining // 2
    # If an affordable pair exists, keep at least one record of each kind,
    # even when the shortest record on one side exceeds half the budget.
    if all(sizes.values()):
        min_belief, min_event = min(sizes["beliefs"]), min(sizes["events"])
        if min_belief + min_event <= remaining:
            share = max(min_belief, min(share, remaining - min_event))
    event_share = remaining - share
    fill("beliefs", share)
    fill("events", event_share)
    # Reuse capacity which one kind cannot fill; never pad or truncate records.
    for key in chosen:
        fill(key, remaining)
        chosen[key] = [item for i, item in enumerate(ranked[key]) if i in selected[key]]
    return chosen


def render(prior):
    if not any(prior.values()):
        return ""
    return "\n\n【已有证据的人物认知与事件因果】\n客观事件不等于每个人知道的事实。人物决策只能使用其认知与当场所得信息；疑似、误解和未知不是客观事实。未记录不等于未知。\n" + json.dumps(prior, ensure_ascii=False)


def capture(db, pid, no, body, prior, llm, *, require_current=False):
    prior_versions = _prior_versions(db, pid, no)
    system = """抽取已写正文中的事件及人物认知变化，不预测后文，不编造人物知道的事情。
返回JSON：text_hash, events:[{id,description,causes,evidence}], beliefs:[{character,topic,claim,status,event_id,evidence}]。
事件编号必须为本章号:从1开始的序号，causes只可引用已提供的历史事件或本章更早事件编号；没有明确因果则为空。
认知status为 confirmed（人物亲见或确切获知）、heard（听说）、suspected（猜测）、mistaken（原文明示误解）、unknown（原文明示不知）。event_id指向该认知的来源事件。evidence必须是本章逐字引文。没有可靠证据就不要记录；两个列表允许为空。"""
    digest = text_digest(body)
    data = llm.json(system, json.dumps({"chapter": no, "text_hash": digest, "prior": prior, "body": body}, ensure_ascii=False), task="story_state")
    if not isinstance(data, dict) or data.get("text_hash") != digest:
        raise StoryError("认知抽取版本不一致")
    events, beliefs = data.get("events"), data.get("beliefs")
    if not isinstance(events, list) or len(events) > 20 or not isinstance(beliefs, list) or len(beliefs) > 40:
        raise StoryError("认知或事件列表不合法")
    known = {e["id"] for e in prior["events"]}
    for idx, event in enumerate(events, 1):
        _fields(event, ("id", "description"))
        _quote(event, body)
        causes = event.get("causes")
        if event["id"] != f"{no}:{idx}" or not isinstance(causes, list) or any(not isinstance(c, str) or c not in known for c in causes):
            raise StoryError("事件编号或因果引用无效")
        known.add(event["id"])
    keys = set()
    for belief in beliefs:
        _fields(belief, ("character", "topic", "claim", "status", "event_id"))
        _quote(belief, body)
        key = (belief["character"], belief["topic"])
        if key in keys or belief["status"] not in ("confirmed", "heard", "suspected", "mistaken", "unknown") or belief["event_id"] not in known:
            raise StoryError("人物认知重复、状态或事件引用无效")
        keys.add(key)
    referenced = {c for e in events for c in e["causes"]} | {b["event_id"] for b in beliefs}
    dependencies = {e["id"]: _event_version(e) for e in prior["events"] if e["id"] in referenced}
    with db.transaction():
        if _prior_versions(db, pid, no) != prior_versions:
            raise StoryError("抽取期间前文版本发生变化")
        if dependencies:
            current_events = {e["id"]: _event_version(e) for e in history(db, pid, no)["events"]}
            if any(current_events.get(k) != v for k, v in dependencies.items()):
                raise StoryError("抽取期间引用的历史事件发生变化")
        if require_current and text_digest(db.val("SELECT text FROM chapter WHERE project_id=? AND no=?", (pid, no), "")) != digest:
            raise StoryError("历史正文在抽取期间发生变化")
        _log(db, pid, "story_state_v2", {"chapter": no, "text_hash": digest, "events": events, "beliefs": beliefs,
             "prior_digest": _prefix_digest(prior_versions), "dependencies": dependencies})


def arc_every(cfg):
    n = int(cfg.get("writing", {}).get("arc_review_every", 5))
    if not 2 <= n <= 10:
        raise StoryError("arc_review_every 必须在2至10之间")
    return n


def arc_review(db, pid, project, cfg, llm, end, candidate=None):
    """Review full consecutive window. Candidate is not saved until it passes."""
    n = arc_every(cfg)
    start = end - n + 1
    if start < 1:
        raise StoryError("跨章窗口不完整")
    chapters = {int(r["no"]): {"title": r["title"], "body": r["text"]} for r in db.q(
        "SELECT no,title,text FROM chapter WHERE project_id=? AND no BETWEEN ? AND ? AND trim(text)<>''", (pid, start, end))}
    if candidate is not None:
        chapters[end] = {"title": candidate[0], "body": candidate[1]}
    if set(chapters) != set(range(start, end + 1)):
        raise StoryError(f"第{start}至{end}章正文不完整，不能跳过跨章审查")
    versions = {str(k): text_digest(v["title"] + "\n" + v["body"]) for k, v in sorted(chapters.items())}
    use_ledger = enabled(cfg, llm, "expectation_ledger_v2")
    state = expectations.ledger(db, pid, start) if use_ledger else {}
    offered = expectations.active(state, end, limit=40)
    for row in _records(db, pid, "arc_review_v2"):
        if row["versions"] == versions and not any(i["severity"] == "high" for i in row["issues"]) and (not use_ledger or row.get("expectation_basis") == digest(state)):
            return row
    system = """独立审查连续章节整体质量，不因单章评分高而放行。评估核心卖点、主线进展、冲突变化、人物主动性、伏笔推进/兑现、读者期待与语言重复。
区分必要蓄势与无效重复，只有明确重大问题才标high。返回JSON：versions（原样返回输入版本映射），summary（阶段变化），expectation（尚待兑现的读者期待），issues:[{severity,kind,message,fix,chapter,evidence}]。chapter为整数，evidence为该章逐字原文。没有问题返回空列表。不要伪造证据。"""
    payload = {"book": {k: project.get(k, "") for k in ("title", "genre", "premise")}, "versions": versions, "chapters": chapters}
    if use_ledger:
        payload.update(expectation_basis=digest(state), active_expectations=offered)
        system += "\n" + expectations.INSTRUCTION
    data = llm.json(system, json.dumps(payload, ensure_ascii=False), task="arc_review")
    _fields(data, ("summary", "expectation"))
    if data.get("versions") != versions or not isinstance(data.get("issues"), list) or len(data["issues"]) > 30:
        raise StoryError("跨章审查版本或格式不合法")
    for i in data["issues"]:
        _fields(i, ("severity", "kind", "message", "fix"))
        ch = i.get("chapter")
        if type(ch) is not int or ch not in chapters or i["severity"] not in ("high", "mid", "low"):
            raise StoryError("跨章问题等级或章节无效")
        _quote(i, chapters[ch]["body"])
    if use_ledger:
        expectations.validate(data, state, {i["id"] for i in offered}, end, chapters)
    else:
        data.pop("expectation_basis", None)
        data.pop("expectation_updates", None)
    _log(db, pid, "arc_review_v2", data)
    high = [i for i in data["issues"] if i["severity"] == "high"]
    if high:
        raise ArcBlocked(f"第{start}至{end}章跨章审核存在{len(high)}项重大问题：" + high[0]["message"], data)
    return data
