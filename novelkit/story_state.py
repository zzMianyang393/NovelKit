"""Version-bound character knowledge, causal events and five-chapter review gates."""
from __future__ import annotations

import json

from . import expectations
from .workflow import digest
from .db import text_digest
from .llm import OpenAICompat
from .memory import lexical_scores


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


QUARANTINE_ACTION = "story_event_quarantine_v1"


def quarantined(db, pid):
    """Editorial tombstones are scoped to a project, event ID and semantic version."""
    return {(r["event_id"], r["version"]) for r in _records(db, pid, QUARANTINE_ACTION)}


def _snapshots(db, pid, no):
    current = {int(r["no"]): text_digest(r["text"]) for r in db.q(
        "SELECT no,text FROM chapter WHERE project_id=? AND no<? AND trim(text)<>''", (pid, no))}
    selected = {}
    for row in _records(db, pid, "story_state_v2"):
        ch = row["chapter"]
        if ch not in selected and current.get(ch) == row["text_hash"]:
            selected[ch] = row
    return current, selected


def projection(db, pid, no, *, extra_quarantine=()):
    """Version-valid projection plus per-chapter repair diagnostics; no writes."""
    current, selected = _snapshots(db, pid, no)
    blocked = quarantined(db, pid) | set(extra_quarantine)
    first_blocked = min((int(eid.split(":")[0]) for eid, _ in blocked), default=no)
    events, beliefs, issues = {}, {}, {}
    prefix = digest("story-prefix-v1")
    for ch, body_hash in sorted(current.items()):
        row = selected.get(ch)
        before = prefix
        prefix = _prefix_step(prefix, ch, body_hash)
        if row is None:
            issues[ch] = ["missing_snapshot"]
            continue
        if "prior_digest" in row:
            matches = row["prior_digest"] == before
        else:
            matches = row.get("prior_versions") == {str(k): v for k, v in current.items() if k < ch}
        if not matches:
            issues[ch] = ["stale_prefix"]
            continue
        deps = row.get("dependencies", {})
        local = set()
        problems = []

        def valid(ref):
            if ref not in events:
                return False
            if ref in local:
                return True
            if ref in deps:
                return deps[ref] == _event_version(events[ref])
            # Old unbound external references cannot prove which version they used.
            # After a quarantine, conservatively require binding for these records.
            return ch < first_blocked

        for event in row["events"]:
            eid = event["id"]
            if (eid, _event_version(event)) in blocked:
                problems.append("quarantined:" + eid)
            elif not all(valid(c) for c in event["causes"]):
                problems.append("dependency:" + eid)
            else:
                events[eid] = event
                local.add(eid)
        for idx, belief in enumerate(row["beliefs"], 1):
            key = (belief["character"], belief["topic"])
            if valid(belief["event_id"]):
                beliefs[key] = belief
            else:
                # Do not silently resurrect an older belief when its update is suspect.
                beliefs.pop(key, None)
                problems.append(f"belief_dependency:{ch}:{idx}")
        # Include declared dependencies even if a legacy/malformed row did not use them.
        if any(not valid(ref) for ref in deps):
            problems.append("stale_dependencies")
        if problems:
            issues[ch] = problems
    return {"events": list(events.values()), "beliefs": list(beliefs.values())}, issues


def history(db, pid, no):
    """Only version-matching and non-quarantined prior snapshots."""
    return projection(db, pid, no)[0]


def _exposure_risks(db, pid, end, state, issues, first):
    """Exposure is not proof of causal use; surface it separately for review."""
    _, selected = _snapshots(db, pid, end)
    versions = {e["id"]: _event_version(e) for e in state["events"]}
    review, unknown = [], []
    for ch, row in sorted(selected.items()):
        if ch <= first or ch in issues:
            continue
        if "context_events" not in row:
            unknown.append(ch)
        elif any(versions.get(eid) != version for eid, version in row["context_events"].items()):
            review.append(ch)
    return {"review_only_chapters": review, "legacy_untracked_chapters": unknown}


def repair_status(db, pid):
    end = db.val("SELECT COALESCE(MAX(no),0) FROM chapter WHERE project_id=?", (pid,)) + 1
    state, issues = projection(db, pid, end)
    blocked = quarantined(db, pid)
    first = min((int(eid.split(":")[0]) for eid, _ in blocked), default=end)
    return {"quarantines": list(_records(db, pid, QUARANTINE_ACTION)), "issues": issues,
            **_exposure_risks(db, pid, end, state, issues, first)}


def preview_quarantine(db, pid, event_id):
    end = db.val("SELECT COALESCE(MAX(no),0) FROM chapter WHERE project_id=?", (pid,)) + 1
    before, old_issues = projection(db, pid, end)
    event = next((e for e in before["events"] if e["id"] == event_id), None)
    if event is None:
        raise StoryError("事件不在当前有效记忆中，不能隔离未知或过期版本")
    version = _event_version(event)
    after, issues = projection(db, pid, end, extra_quarantine=[(event_id, version)])
    surviving = {e["id"] for e in after["events"]}
    affected = {ch: [p for p in problems if p not in old_issues.get(ch, [])]
                for ch, problems in issues.items()}
    return {"event_id": event_id, "version": version, "source_event": event,
            "blocked_events": [e["id"] for e in before["events"] if e["id"] not in surviving],
            "affected_chapters": [ch for ch, problems in affected.items() if problems],
            "new_issues": {ch: problems for ch, problems in affected.items() if problems},
            **_exposure_risks(db, pid, end, after, issues, int(event_id.split(":")[0]))}


def quarantine_event(db, pid, event_id, version, reason):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise StoryError("隔离需要明确原因（最多1000字符）")
    with db.transaction():
        if (event_id, version) in quarantined(db, pid):
            return {"status": "already_quarantined", "event_id": event_id, "version": version}
        result = preview_quarantine(db, pid, event_id)
        if result["version"] != version:
            raise StoryError("事件版本已变化，请重新预览")
        _log(db, pid, QUARANTINE_ACTION, {"event_id": event_id, "version": version, "reason": reason.strip()})
        return {"status": "quarantined", **result}


def _outline_terms(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _outline_terms(child)
    elif isinstance(value, list):
        for child in value:
            yield from _outline_terms(child)


def _rank_events(prior, outline, beliefs):
    recent = list(reversed(prior["events"]))
    query = " ".join(_outline_terms(outline))
    scores = lexical_scores(query, [e["description"] for e in recent], limit=96)
    direct = [e for score, e in sorted(zip(scores, recent), key=lambda item: -item[0]) if score > 0]
    by_id = {e["id"]: e for e in recent}
    # Retain near context, then surface a small number of valid causal anchors.
    anchors = [ref for e in direct[:3] for ref in e["causes"]]
    anchors += [b["event_id"] for b in beliefs if b["character"] in query and b["topic"] in query][:3]
    ordered = direct[:2] + recent[:1] + [by_id[ref] for ref in anchors if ref in by_id] + direct[2:] + recent
    unique = {}
    for event in ordered:
        unique.setdefault(event["id"], event)
    return list(unique.values())


def context(db, pid, no, outline, budget=3000):
    if not 0 <= budget <= 12000:
        raise StoryError("story_context_chars 超出范围")
    prior = history(db, pid, no)
    query = json.dumps(outline, ensure_ascii=False)
    beliefs = sorted(prior["beliefs"], key=lambda b: (b["character"] in query, b["topic"] in query), reverse=True)
    events = _rank_events(prior, outline, beliefs)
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
    context_events = {e["id"]: _event_version(e) for e in prior["events"]}
    dependencies = {eid: version for eid, version in context_events.items() if eid in referenced}
    with db.transaction():
        if _prior_versions(db, pid, no) != prior_versions:
            raise StoryError("抽取期间前文版本发生变化")
        blocked = quarantined(db, pid)
        if any((event["id"], _event_version(event)) in blocked for event in events):
            raise StoryError("抽取重现已隔离的错误事件版本")
        if context_events or prior["beliefs"]:
            current = history(db, pid, no)
            current_events = {e["id"]: _event_version(e) for e in current["events"]}
            if any(current_events.get(k) != v for k, v in context_events.items()):
                raise StoryError("抽取期间提供的历史事件发生变化")
            current_beliefs = {(b["character"], b["topic"]): _event_version(b) for b in current["beliefs"]}
            if any(current_beliefs.get((b["character"], b["topic"])) != _event_version(b) for b in prior["beliefs"]):
                raise StoryError("抽取期间提供的人物认知发生变化")
        if require_current and text_digest(db.val("SELECT text FROM chapter WHERE project_id=? AND no=?", (pid, no), "")) != digest:
            raise StoryError("历史正文在抽取期间发生变化")
        _log(db, pid, "story_state_v2", {"chapter": no, "text_hash": digest, "events": events, "beliefs": beliefs,
             "prior_digest": _prefix_digest(prior_versions), "dependencies": dependencies, "context_events": context_events})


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
