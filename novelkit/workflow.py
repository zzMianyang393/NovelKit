"""Version-bound checkpoints and bounded adaptation of unwritten outlines."""
from __future__ import annotations

import hashlib
import json

from .db import now, text_digest
from .llm import OpenAICompat


def enabled(cfg, llm, key):
    return bool(cfg.get("writing", {}).get(key, isinstance(llm, OpenAICompat)))


def digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def chapter_basis(db, pid, no):
    return [(r["no"], r["title"], r["outline"], text_digest(r["text"])) for r in db.q(
        "SELECT no,title,outline,text FROM chapter WHERE project_id=? AND no<=? ORDER BY no", (pid, no))]


def fingerprint(db, pid, no, title, ctx, cfg, llm, extra):
    chapters = chapter_basis(db, pid, no)
    model = {k: getattr(llm, k, None) for k in ("name", "model", "extract_model", "temperature", "extract_temperature", "max_tokens", "base_url", "task_models", "json_mode", "stream_usage", "route_signature")}
    return digest(["workflow-v1", chapters, no, title, ctx, cfg.get("writing", {}), model, extra])


class Checkpoint:
    def __init__(self, db, pid, no, signature):
        self.db, self.pid, self.no, self.signature = db, pid, no, signature
        with db.transaction():
            db.ex("""CREATE TABLE IF NOT EXISTS creative_checkpoint (
                project_id INTEGER NOT NULL, chapter_no INTEGER NOT NULL,
                signature TEXT NOT NULL, payload TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY(project_id,chapter_no))""")

    def load(self):
        row = self.db.one("SELECT signature,payload FROM creative_checkpoint WHERE project_id=? AND chapter_no=?", (self.pid, self.no))
        if row and row["signature"] == self.signature:
            return json.loads(row["payload"])
        return {}

    def save(self, state):
        with self.db.transaction():
            self.db.ex("""INSERT INTO creative_checkpoint(project_id,chapter_no,signature,payload,updated_at)
                VALUES(?,?,?,?,?) ON CONFLICT(project_id,chapter_no) DO UPDATE SET
                signature=excluded.signature,payload=excluded.payload,updated_at=excluded.updated_at""",
                (self.pid, self.no, self.signature, json.dumps(state, ensure_ascii=False), now()))


def clear(db, pid, no):
    if db.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name='creative_checkpoint'"):
        db.ex("DELETE FROM creative_checkpoint WHERE project_id=? AND chapter_no=?", (pid, no))


EDIT_FIELDS = ("goal", "conflict", "turn", "hook")


def _future(db, pid, start, count):
    return [dict(r) for r in db.q("""SELECT no,title,outline,arc,volume_no FROM chapter
        WHERE project_id=? AND no BETWEEN ? AND ? AND status='planned' AND trim(text)='' ORDER BY no""",
        (pid, start, start + count - 1))]


def adapt(db, pid, project, cfg, llm, start, arc):
    """Use the last passed arc to adapt only existing, unwritten chapter plans.

    Each plan is version-checked again inside the update transaction. Once an
    arc version was applied, subsequent manual outline changes are preserved.
    """
    count = int(cfg.get("writing", {}).get("dynamic_outline_count", 5))
    if not 1 <= count <= 5:
        raise ValueError("dynamic_outline_count 必须在1至5之间")
    if any(i["severity"] == "high" for i in arc["issues"]):
        raise ValueError("未通过阶段审查，不得自动调整后续大纲")
    key = digest([start, arc["versions"]])
    for row in db.q("SELECT detail FROM run_log WHERE project_id=? AND action='outline_adapt_v2' ORDER BY id DESC", (pid,)):
        if json.loads(row["detail"])["key"] == key:
            return False
    rows = _future(db, pid, start, count)
    if not rows:
        return False
    plans = [{**r, "base_hash": digest(r), "outline": json.loads(r["outline"] or "{}")} for r in rows]
    payload = {"key": key, "book": {k: project.get(k, "") for k in ("title", "genre", "premise", "style")},
               "arc_review": arc, "plans": plans}
    system = """你是长篇剧情策划。根据刚刚通过的阶段审查，判断未来尚未创作的计划是否需要调整。
保留既定卷、剧情弧、人物、伏笔及主线定位；计划不是已经发生的事实。优先兑现真实读者期待，避免重复桥段。
只返回JSON：key（照抄）、reason（说明为何调整或保留）、changes（列表，可为空）。每项含 no（整数）、base_hash（照抄）、goal、conflict、turn、hook（非空字符串）。只可修改输入中的章节；不修改标题、其他大纲字段或已创作章节。无需调整就返回空列表。"""
    data = llm.json(system, json.dumps(payload, ensure_ascii=False), task="outline_adapt")
    if not isinstance(data, dict) or data.get("key") != key or not isinstance(data.get("reason"), str) or not data["reason"].strip() or len(data["reason"]) > 1000 or not isinstance(data.get("changes"), list):
        raise ValueError("动态大纲返回格式或阶段版本无效")
    by_no = {r["no"]: r for r in rows}
    seen, edits = set(), []
    for item in data["changes"]:
        if not isinstance(item, dict) or type(item.get("no")) is not int or item["no"] not in by_no or item["no"] in seen:
            raise ValueError("动态大纲包含重复或越界章节")
        no = item["no"]
        seen.add(no)
        old = by_no[no]
        if item.get("base_hash") != digest(old) or any(not isinstance(item.get(k), str) or not item[k].strip() or len(item[k]) > 500 for k in EDIT_FIELDS):
            raise ValueError("动态大纲字段或原始版本不合法")
        outline = json.loads(old["outline"] or "{}")
        outline.update({k: item[k] for k in EDIT_FIELDS})
        edits.append((old, outline))
    with db.transaction():
        # Recheck both the accepted arc and future plans after the model call.
        for no, expected in arc["versions"].items():
            row = db.one("SELECT title,text FROM chapter WHERE project_id=? AND no=?", (pid, int(no)))
            if not row or text_digest(row["title"] + "\n" + row["text"]) != expected:
                raise ValueError("阶段正文已变化，取消动态大纲提交")
        if _future(db, pid, start, count) != rows:
            raise ValueError("后续大纲已变化，取消动态大纲提交")
        for old, outline in edits:
            db.ex("UPDATE chapter SET outline=?,updated_at=? WHERE project_id=? AND no=? AND status='planned' AND trim(text)=''",
                  (json.dumps(outline, ensure_ascii=False), now(), pid, old["no"]))
        db.log(pid, "outline_adapt_v2", json.dumps({"key": key, "reason": data["reason"], "before": [x[0] for x in edits], "after": [{"no": x[0]["no"], "outline": x[1]} for x in edits]}, ensure_ascii=False))
    return bool(edits)
