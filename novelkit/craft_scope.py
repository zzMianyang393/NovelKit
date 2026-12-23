"""Optional applicability gates and explicit import of research candidates."""
from __future__ import annotations

import json
import re


META = ("applicable_when", "limitations_and_counterexamples", "research_ref")


def validate_metadata(data):
    out = {}
    for key in META:
        if key in data:
            value = data[key]
            if not isinstance(value, str) or not value.strip() or len(value) > 500:
                raise ValueError(f"{key} 须为1至500字符")
            out[key] = value.strip()
    if "scope" in data:
        scope = data["scope"]
        if not isinstance(scope, dict) or set(scope) - {"genres", "triggers", "exclude"}:
            raise ValueError("scope 只支持 genres/triggers/exclude")
        normalized = {}
        for key in ("genres", "triggers", "exclude"):
            values = scope.get(key, [])
            if not isinstance(values, list) or len(values) > 12 or any(not isinstance(v, str) or not v.strip() or len(v) > 40 for v in values):
                raise ValueError(f"scope.{key} 须为最多12个短标签")
            normalized[key] = list(dict.fromkeys(v.strip().casefold() for v in values))
        out["scope"] = normalized
    if "research_ref" in out and (not all(k in out for k in META) or not out.get("scope", {}).get("triggers")):
        raise ValueError("研究经验须保留适用条件、反例及明确触发词")
    return out


def applies(data, genre, situation):
    """Conservative literal gate, not a semantic applicability classifier."""
    scope = data.get("scope", {})
    if not scope:
        return True
    situation = situation.casefold()
    if scope.get("genres") and genre.strip().casefold() not in scope["genres"]:
        return False
    if any(t in situation for t in scope.get("exclude", [])):
        return False
    return not scope.get("triggers") or any(t in situation for t in scope["triggers"])


def import_candidate(db, pid, file, pack, item_id, triggers, *, genres=(), exclude=()):
    """Import one selected public research summary as pending, never approve it."""
    from . import craft_memory
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", pack) or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", item_id):
        raise ValueError("知识包或条目编号无效")
    rows = [json.loads(line) for line in file.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    selected = [row for row in rows if isinstance(row, dict) and row.get("id") == item_id]
    if len(selected) != 1:
        raise ValueError("研究条目不存在或编号不唯一")
    row = selected[0]
    if row.get("status") != "candidate" or row.get("mandatory") is not False:
        raise ValueError("只允许导入非强制候选研究经验")
    ref = pack + ":" + item_id
    data = dict(situation=row["applicable_when"], weak="不分场景地套用该经验",
                preferred=row["claim"], reason=row["evidence_level"], tags=[row["category"]],
                applicable_when=row["applicable_when"], limitations_and_counterexamples=row["limitations_and_counterexamples"],
                research_ref=ref, scope=dict(genres=list(genres), triggers=list(triggers), exclude=list(exclude)))
    return craft_memory.add(db, pid, "lesson", data, "research:" + ref)
