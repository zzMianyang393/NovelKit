"""记忆检索层：索引正文/档案/事件/伏笔，支持中文子串式检索与排序。"""
from __future__ import annotations

import json
import math
import re

from .db import DB, now
from .textutil import fts_query, index_tokens, query_tokens, truncate

SEGMENT_SIZE = 520
SEGMENT_OVERLAP = 60

KIND_WEIGHT = {
    "character": 1.15,
    "world": 1.05,
    "foreshadow": 1.0,
    "event": 0.95,
    "summary": 0.9,
    "chapter": 0.85,
    "idea": 0.9,
}


def split_segments(text: str, size: int = SEGMENT_SIZE, overlap: int = SEGMENT_OVERLAP) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    segs: list[str] = []
    buf = ""
    for p in paras:
        while len(p) > size:
            if buf:
                segs.append(buf)
                buf = ""
            segs.append(p[:size])
            p = p[size - overlap:]
        if len(buf) + len(p) + 2 <= size:
            buf = (buf + "\n\n" + p).strip() if buf else p
        else:
            if buf:
                segs.append(buf)
            buf = p
    if buf:
        segs.append(buf)
    return segs


def index_chunk(db: DB, pid: int, kind: str, ref_id: int, label: str,
                text: str, chapter_no: int = 0, split: bool = False) -> None:
    """重建某条记忆的检索分块。"""
    old = list(db.q("SELECT id FROM chunk WHERE project_id=? AND kind=? AND ref_id=?", (pid, kind, ref_id)))
    for r in old:
        db.ex("DELETE FROM chunk_fts WHERE rowid=?", (r["id"],))
    db.ex("DELETE FROM chunk WHERE project_id=? AND kind=? AND ref_id=?", (pid, kind, ref_id))
    if not (text or "").strip():
        return
    pieces = split_segments(text) if split else [text]
    for i, piece in enumerate(pieces):
        lbl = label if len(pieces) == 1 else f"{label} #{i + 1}"
        cid = db.ex(
            "INSERT INTO chunk(project_id, kind, ref_id, chapter_no, label, text, tokens) VALUES(?,?,?,?,?,?,?)",
            (pid, kind, ref_id, chapter_no, lbl, piece, index_tokens(piece, 1600)))
        db.ex("INSERT OR REPLACE INTO chunk_fts(rowid, tokens) VALUES(?,?)", (cid, index_tokens(piece, 1600)))


def drop_chunk(db: DB, pid: int, kind: str, ref_id: int) -> None:
    for r in list(db.q("SELECT id FROM chunk WHERE project_id=? AND kind=? AND ref_id=?", (pid, kind, ref_id))):
        db.ex("DELETE FROM chunk_fts WHERE rowid=?", (r["id"],))
    db.ex("DELETE FROM chunk WHERE project_id=? AND kind=? AND ref_id=?", (pid, kind, ref_id))


def reindex_all(db: DB, pid: int) -> int:
    for r in list(db.q("SELECT id FROM chunk WHERE project_id=?", (pid,))):
        db.ex("DELETE FROM chunk_fts WHERE rowid=?", (r["id"],))
    db.ex("DELETE FROM chunk WHERE project_id=?", (pid,))
    n = 0
    for r in db.q("SELECT * FROM chapter WHERE project_id=? AND text<>'' ORDER BY no", (pid,)):
        index_chunk(db, pid, "chapter", r["id"], f"第{r['no']}章 {r['title']}",
                    r["text"], r["no"], split=True)
        n += 1
        if r["summary"]:
            index_chunk(db, pid, "summary", r["id"], f"第{r['no']}章摘要", r["summary"], r["no"])
    for r in db.q("SELECT * FROM character WHERE project_id=?", (pid,)):
        index_chunk(db, pid, "character", r["id"], f"人物·{r['name']}",
                    _character_blob(r), r["last_chapter"] or 0)
        n += 1
    for r in db.q("SELECT * FROM world_entry WHERE project_id=?", (pid,)):
        index_chunk(db, pid, "world", r["id"], f"设定·{r['name']}",
                    f"{r['name']}（{r['category']}）{r['detail']}\n规则：{r['rules']}", r["first_chapter"] or 0)
        n += 1
    for r in db.q("SELECT * FROM timeline_event WHERE project_id=?", (pid,)):
        index_chunk(db, pid, "event", r["id"], f"事件·{r['title']}",
                    f"{r['story_time']} {r['title']} {r['detail']} 参与：{r['participants']}", r["chapter_no"])
        n += 1
    for r in db.q("SELECT * FROM foreshadow WHERE project_id=?", (pid,)):
        index_chunk(db, pid, "foreshadow", r["id"], f"伏笔·{r['code']} {r['title']}",
                    f"{r['title']}：{r['detail']} 线索：{r['clues']}", r["planted_chapter"])
        n += 1
    return n


def _character_blob(r) -> str:
    parts = [f"{r['name']}（{r['role'] or '人物'}）"]
    if r["aliases"]:
        parts.append(f"别名：{r['aliases']}")
    for k, label in (("appearance", "外貌"), ("personality", "性格"), ("background", "来历"),
                     ("goal", "目标"), ("secret", "秘密"), ("speech", "说话方式"), ("notes", "备注")):
        if r[k]:
            parts.append(f"{label}：{r[k]}")
    return "｜".join(parts)


def foreshadow_before(row, no: int) -> dict | None:
    """Project dated clues and payoff into the beginning of chapter no."""
    r = dict(row)
    planted = int(r["planted_chapter"] or 0)
    if planted >= no:
        return None
    raw = DB.jloads(r["clues"], [])
    clues = [c for c in raw if isinstance(c, dict) and type(c.get("ch")) is int
             and 0 <= c["ch"] < no] if isinstance(raw, list) else []
    clues.sort(key=lambda c: c["ch"])
    r["clues"] = json.dumps(clues, ensure_ascii=False)
    payoff = int(r["payoff_chapter"] or 0)
    if r["status"] == "resolved" and payoff >= no:
        r["status"] = "open"
        r["payoff_chapter"], r["payoff_note"] = 0, ""
    if r["status"] in ("open", "reinforced"):
        r["status"] = "reinforced" if any(c["ch"] > planted for c in clues) else "open"
    return r


def lexical_scores(query: str, texts: list[str], limit: int = 24) -> list[float]:
    """Weighted lexical coverage within the supplied eligible corpus, not global FTS stats."""
    terms = set(query_tokens(query, limit))
    if not terms:
        return [0.0] * len(texts)
    normalized = [(body or "").casefold() for body in texts]
    matches = [{t for t in terms if t in body} for body in normalized]
    counts = {t: 0 for t in terms}
    for found in matches:
        for t in found:
            counts[t] += 1
    weights = {t: 1 + math.log((len(texts) + 1) / (counts[t] + 1)) for t in terms}
    total = sum(weights[t] for t in sorted(terms))
    return [sum(weights[t] for t in sorted(found)) / total for found in matches]


def _historical_search(db, pid, query, kinds, k, no, exclude_labels, diverse_chapters):
    # Project mutable foreshadow records before candidate selection. A global FTS
    # shortlist can otherwise hide valid old clues behind hundreds of future matches.
    sql = "SELECT * FROM chunk WHERE project_id=? AND kind<>'foreshadow' AND (chapter_no=0 OR chapter_no<?)"
    args = [pid, no]
    if kinds:
        sql += " AND kind IN (%s)" % ",".join("?" * len(kinds))
        args.extend(kinds)
    rows = [dict(r) for r in db.q(sql, args)]
    if not kinds or "foreshadow" in kinds:
        for source in db.q("SELECT * FROM foreshadow WHERE project_id=? AND planted_chapter<?", (pid, no)):
            fs = foreshadow_before(source, no)
            if fs is not None:
                rows.append(dict(kind="foreshadow", ref_id=fs["id"], chapter_no=fs["planted_chapter"],
                                 label=f"伏笔·{fs['code']} {fs['title']}",
                                 text=f"{fs['title']}：{fs['detail']} 线索：{fs['clues']}", status=fs["status"]))
    excluded = set(exclude_labels or [])
    rows = [r for r in rows if r["label"] not in excluded]
    scored = []
    for r, cov in zip(rows, lexical_scores(query, [r["text"] for r in rows])):
        if cov > 0:
            hit = {key: r[key] for key in ("kind", "ref_id", "chapter_no", "label", "text")}
            if "status" in r:
                hit["status"] = r["status"]
            score = 3 * cov + KIND_WEIGHT.get(r["kind"], 0.8)
            hit["score"] = round(score, 3)
            scored.append((score, hit))
    scored.sort(key=lambda item: (-item[0], item[1]["chapter_no"], item[1]["kind"], item[1]["ref_id"], item[1]["label"]))
    hits = [hit for _, hit in scored]
    if diverse_chapters:
        # Diversify before applying k, not after an arbitrary shortlist.
        distinct, extra, seen = [], [], set()
        for hit in hits:
            if hit["chapter_no"] not in seen:
                distinct.append(hit)
                seen.add(hit["chapter_no"])
            elif hit["kind"] != "summary":
                extra.append(hit)
        hits = distinct + extra
    return hits[:max(0, k)]


def search(db: DB, pid: int, query: str, kinds: list[str] | None = None, k: int = 8,
           before_chapter: int | None = None, exclude_labels: list[str] | None = None,
           *, diverse_chapters: bool = False) -> list[dict]:
    """历史检索先限定章节再排序；无章节限制时沿用 FTS5。"""
    query = (query or "").strip()
    if not query or k <= 0:
        return []
    if before_chapter:
        return _historical_search(db, pid, query, kinds, k, before_chapter, exclude_labels, diverse_chapters)
    match = fts_query(query, 24)
    if not match:
        return []
    sql = ("SELECT c.*, bm25(chunk_fts) AS s FROM chunk_fts "
           "JOIN chunk c ON c.id = chunk_fts.rowid WHERE chunk_fts MATCH ? AND c.project_id = ?")
    args: list = [match, pid]
    if kinds:
        sql += " AND c.kind IN (%s)" % ",".join("?" * len(kinds))
        args += kinds
    sql += " ORDER BY s LIMIT 200"
    rows = db.q(sql, args)
    qtoks = set(query_tokens(query, 24))
    scored = []
    for i, r in enumerate(rows):
        text = r["text"] or ""
        cov = sum(1 for t in qtoks if t in text) / max(1, len(qtoks))
        if cov <= 0:
            continue
        score = cov * 3.0 + KIND_WEIGHT.get(r["kind"], 0.8) + (1.0 - i / max(1, len(rows))) * 0.6
        scored.append((score, r))
    scored.sort(key=lambda x: (-x[0], x[1]["chapter_no"]))
    out = []
    dropped = set(exclude_labels or [])
    for score, r in scored:
        if r["label"] in dropped:
            continue
        out.append({
            "kind": r["kind"], "ref_id": r["ref_id"], "chapter_no": r["chapter_no"],
            "label": r["label"], "text": r["text"], "score": round(score, 3),
        })
        if len(out) >= k:
            break
    return out


def search_simple(db: DB, pid: int, term: str, k: int = 10) -> list[dict]:
    """兜底：直接子串匹配（应对单字/短查询）。"""
    term = (term or "").strip()
    if not term:
        return []
    rows = db.q(
        "SELECT * FROM chunk WHERE project_id=? AND text LIKE ? ORDER BY chapter_no LIMIT ?",
        (pid, f"%{term}%", k))
    return [{"kind": r["kind"], "ref_id": r["ref_id"], "chapter_no": r["chapter_no"],
             "label": r["label"], "text": r["text"], "score": 0.0} for r in rows]


def find_character(db: DB, pid: int, name: str):
    name = (name or "").strip()
    if not name:
        return None
    row = db.one("SELECT * FROM character WHERE project_id=? AND name=?", (pid, name))
    if row:
        return row
    for r in db.q("SELECT * FROM character WHERE project_id=?", (pid,)):
        al = [a.strip() for a in (r["aliases"] or "").replace("，", ",").split(",") if a.strip()]
        if name in al:
            return r
    # 姓氏+名字的包含关系（如“沈砚”vs“沈砚之”）
    for r in db.q("SELECT * FROM character WHERE project_id=?", (pid,)):
        if len(name) >= 2 and (name in r["name"] or r["name"] in name):
            return r
    return None


def character_state_at(db: DB, cid: int, chapter_no: int):
    row = db.one("SELECT * FROM character_state WHERE character_id=? AND chapter_no<=? "
                 "ORDER BY chapter_no DESC LIMIT 1", (cid, chapter_no))
    return row


def render_hits(hits: list[dict], width: int = 260) -> str:
    if not hits:
        return "（无相关历史片段）"
    lines = []
    for h in hits:
        head = f"[{h['kind']}] {h['label']}"
        if h["chapter_no"]:
            head += f"（第{h['chapter_no']}章）"
        if h.get("status"):
            head += f" [{h['status']}]"
        body = re.sub(r"\s+", " ", h["text"] or "")
        lines.append(f"{head}\n{truncate(body, width)}")
    return "\n".join(lines)
