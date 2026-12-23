"""Bounded craft retrieval: filter first, rank, then validate only selected sources."""
from __future__ import annotations

import json
import re

from .db import text_digest
from .craft_scope import applies


def terms(text):
    words = set(re.findall(r"[a-z0-9_]+", text.lower()))
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(run[i:i+2] for i in range(len(run)-1))
    return words


def retrieve(db, pid, no, query, limit=4, budget=2400, *, genre="", situation=None):
    if type(limit) is not int or type(budget) is not int or not 0 <= limit <= 10 or not 0 <= budget <= 8000:
        raise ValueError("创作知识检索预算无效")
    if budget < 2 or not db.val("SELECT 1 FROM sqlite_master WHERE type='table' AND name='craft_case'"):
        return []
    # Exclude unapproved and future records before loading JSON. Existing databases need no migration.
    rows = db.q("SELECT id,kind,payload,chapter_no,version_hash FROM craft_case WHERE project_id=? AND status='approved' AND chapter_no<? ORDER BY id DESC", (pid, no))
    situation = query if situation is None else situation
    q, lower = terms(query), query.lower()
    profiles, ranked = [], []
    for row in rows:
        if row["kind"] != "profile" and not limit:
            continue
        data = json.loads(row["payload"])
        if row["kind"] == "profile":
            profiles.append((row, data))
            continue
        if not applies(data, genre, situation):
            continue
        trigger_hits = sum(t in situation.casefold() for t in data.get("scope", {}).get("triggers", []))
        score = 5 * trigger_hits + 3 * sum(t.lower() in lower for t in data["tags"]) + len(q & terms(data["situation"] + " " + " ".join(data["tags"])))
        if score:
            ranked.append((score, row["id"], row, data))
    ranked.sort(key=lambda item: (-item[0], -item[1]))
    hashes = {}
    chosen = []
    used = 2  # JSON list brackets; default separators add two chars between entries.
    def current(row):
        from .study_craft import eligible
        if not eligible(db,pid,row["id"]):
            return False
        ch = row["chapter_no"]
        if not ch:
            return True
        if ch not in hashes:
            body = db.val("SELECT text FROM chapter WHERE project_id=? AND no=?", (pid, ch), "")
            hashes[ch] = text_digest(body) if body else ""
        return bool(hashes[ch] and hashes[ch] == row["version_hash"])
    def append(row, data):
        nonlocal used
        item = {"id": row["id"], "kind": row["kind"], **{k: v for k, v in data.items() if k != "evidence"}}
        cost = len(json.dumps(item, ensure_ascii=False)) + (2 if chosen else 0)
        if used + cost > budget or not current(row):
            return False
        chosen.append(item)
        used += cost
        return True
    for row, data in profiles:
        if current(row):
            append(row, data)
            break
    count = 0
    for _, _, row, data in ranked:
        if count >= limit:
            break
        if append(row, data):
            count += 1
    return chosen
