"""档案维护：把抽取出的结构化事实写进各类记忆表，并支持按章回滚。"""
from __future__ import annotations

import json
import re

from .db import DB, now, text_digest
from . import insight, revisions
from .memory import drop_chunk, index_chunk, _character_blob, foreshadow_before
from .textutil import clean, truncate, word_count

WORLD_CATS = {"location", "faction", "item", "rule", "concept", "event", "creature", "org"}


class ExtractionError(ValueError):
    """抽取数据无效、章号/正文错配或未通过证据门禁（动库前拦截）。"""


class ConcurrencyError(ValueError):
    """提交前检测到章节正文已被并发修改。"""


def chapter_text_hash(ch) -> str:
    """读取或即时计算章节正文哈希（兼容旧库无 text_hash 列）。"""
    if not ch:
        return ""
    keys = ch.keys() if hasattr(ch, "keys") else ()
    if "text_hash" in keys and ch["text_hash"]:
        return str(ch["text_hash"])
    return text_digest(ch["text"] or "")


def pending_extract_chapters(db: DB, pid: int) -> list[int]:
    """返回已有正文但抽取未完成/失败/与当前正文版本不一致的章号列表（升序）。兼容旧库。"""
    rows = db.q("SELECT * FROM chapter WHERE project_id=? AND trim(text)<>'' ORDER BY no", (pid,))
    pending: list[int] = []
    for r in rows:
        no = int(r["no"])
        keys = r.keys()
        has_fail = db.one(
            "SELECT 1 FROM flag WHERE project_id=? AND chapter_no=? AND kind='抽取失败' AND resolved=0 LIMIT 1",
            (pid, no),
        ) is not None
        if has_fail:
            pending.append(no)
            continue
        if "extract_status" in keys:
            st = (r["extract_status"] or "").strip()
            cur_h = chapter_text_hash(r)
            ext_h = (r["extracted_hash"] or "").strip() if "extracted_hash" in keys else ""
            if st in ("pending", "failed"):
                pending.append(no)
                continue
            if st == "done" and cur_h and ext_h and ext_h != cur_h:
                pending.append(no)
                continue
            if st == "done":
                continue
        # 兼容旧库（extract_status 为空或无此列）：按是否有摘要/事件/角色状态判断
        has_derived = bool((r["summary"] or "").strip())
        if not has_derived:
            has_derived = db.one(
                "SELECT 1 FROM timeline_event WHERE project_id=? AND chapter_no=? LIMIT 1", (pid, no)
            ) is not None
        if not has_derived:
            has_derived = db.one(
                "SELECT 1 FROM character_state WHERE project_id=? AND chapter_no=? LIMIT 1", (pid, no)
            ) is not None
        if not has_derived:
            pending.append(no)
    return pending


def _s(v, limit: int = 0) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = "、".join(str(x) for x in v if x)
    elif isinstance(v, dict):
        v = json.dumps(v, ensure_ascii=False)
    out = str(v).strip()
    if limit and len(out) > limit:
        out = out[:limit]
    return out


def _i(v, default: int = 3) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(1, min(5, n))


def next_fs_code(db: DB, pid: int) -> str:
    rows = db.q("SELECT code FROM foreshadow WHERE project_id=?", (pid,))
    nums = []
    for r in rows:
        m = re.search(r"(\d+)", r["code"] or "")
        if m:
            nums.append(int(m.group(1)))
    return f"FS-{(max(nums) + 1) if nums else 1:03d}"


# ---------------- 人物 ----------------

def upsert_character(db: DB, pid: int, data: dict, chapter_no: int) -> int | None:
    name = _s(data.get("name"), 40)
    if not name:
        return None
    row = db.one("SELECT * FROM character WHERE project_id=? AND name=?", (pid, name))
    if row is None:
        # 别名/包含关系对齐，避免同一人重复建档
        for cand in db.q("SELECT * FROM character WHERE project_id=?", (pid,)):
            aliases = [a.strip() for a in (cand["aliases"] or "").replace("，", ",").split(",") if a.strip()]
            if name in aliases or (len(name) >= 2 and name in (cand["name"] or "")):
                row = cand
                break
    fields = {
        "role": _s(data.get("role"), 40),
        "status": _s(data.get("status"), 20),
        "appearance": _s(data.get("appearance"), 400),
        "personality": _s(data.get("personality"), 400),
        "background": _s(data.get("background"), 600),
        "goal": _s(data.get("goal"), 300),
        "arc": _s(data.get("arc"), 500),
        "secret": _s(data.get("secret"), 400),
        "speech": _s(data.get("speech"), 300),
        "notes": _s(data.get("note") or data.get("notes"), 400),
    }
    aliases = data.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [a.strip() for a in aliases.replace("，", ",").split(",") if a.strip()]
    alias_str = ",".join(_s(a, 20) for a in aliases if a)

    fc_hint = int(data.get("first_chapter") or 0) if str(data.get("first_chapter") or "").isdigit() else 0
    if row is None:
        fc = fc_hint or chapter_no
        cid = db.ex(
            """INSERT INTO character(project_id,name,aliases,role,status,appearance,personality,background,
               goal,arc,secret,speech,notes,first_chapter,last_chapter,importance,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, name, alias_str, fields["role"] or "配角", fields["status"] or "active",
             fields["appearance"], fields["personality"], fields["background"], fields["goal"],
             fields["arc"], fields["secret"], fields["speech"], fields["notes"], fc, chapter_no,
             _i(data.get("importance"), 3), now()))
    else:
        cid = row["id"]
        seen, merged = set(), []
        for x in ((row["aliases"] or "") + "," + alias_str).split(","):
            x = x.strip()
            if x and x not in seen:
                seen.add(x)
                merged.append(x)
        new_alias = ",".join(merged)
        updates = {}
        for k, v in fields.items():
            if v:
                updates[k] = v
        # 尚未在正文中出场的人，允许 seed 修正计划登场章号；
        # 已经有正文状态的人不能被后来的计划覆盖真实首次出场时间。
        if fc_hint and (not row["first_chapter"] or (chapter_no == 0 and not row["last_chapter"])):
            updates["first_chapter"] = fc_hint
        elif chapter_no > 0 and (not row["first_chapter"] or chapter_no < row["first_chapter"]):
            updates["first_chapter"] = chapter_no
        if chapter_no == 0 and row["status"] in ("dead", "sealed"):
            updates.pop("status", None)
        sets = ", ".join(f"{k}=?" for k in updates) or "role=role"
        args = list(updates.values()) + [max(chapter_no, row["last_chapter"] or 0), new_alias, now(), cid]
        db.ex(f"UPDATE character SET {sets}, last_chapter=?, aliases=?, updated_at=? WHERE id=?", args)

    if "disclosures" in data:
        staged = []
        for disclosure in data.get("disclosures") or []:
            if not isinstance(disclosure, dict):
                continue
            try:
                starts = int(disclosure.get("from_chapter") or 0)
            except (TypeError, ValueError):
                continue
            if starts < 1:
                continue
            public = {key: _s(disclosure.get(key), 600)
                      for key in ("appearance", "personality", "speech", "background", "goal", "notes")
                      if disclosure.get(key)}
            if public:
                staged.append({"from_chapter": starts, **public})
        db.ex("UPDATE character SET disclosures=? WHERE id=?",
              (json.dumps(sorted(staged, key=lambda item: item["from_chapter"]), ensure_ascii=False), cid))

    # 秘密披露闸门：secret_from > 0 才生效，0 表示一直可见（注意不可用 _i 截断到 5）
    try:
        sf = max(0, int(data.get("secret_from") or 0))
    except (TypeError, ValueError):
        sf = 0
    if sf:
        db.ex("UPDATE character SET secret_from=? WHERE id=?", (sf, cid))
    _touch_state(db, pid, cid, chapter_no, data)
    return cid


def _touch_state(db: DB, pid: int, cid: int, chapter_no: int, data: dict) -> None:
    loc = _s(data.get("location"), 120)
    cond = _s(data.get("condition"), 200)
    goal = _s(data.get("goal"), 200)
    know = _s(data.get("knowledge"), 300)
    note = _s(data.get("note") or data.get("relation_note"), 300)
    if not any([loc, cond, goal, know, note]):
        return
    prev = db.one("SELECT * FROM character_state WHERE character_id=? AND chapter_no=?",
                  (cid, chapter_no))
    if prev is None:
        db.ex("""INSERT INTO character_state(project_id,character_id,chapter_no,location,condition,goal,knowledge,note,created_at)
                 VALUES(?,?,?,?,?,?,?,?,?)""",
              (pid, cid, chapter_no, loc, cond, goal, know, note, now()))
    else:
        db.ex("""UPDATE character_state SET location=?,condition=?,goal=?,knowledge=?,note=? WHERE id=?""",
              (loc or prev["location"], cond or prev["condition"], goal or prev["goal"],
               know or prev["knowledge"], note or prev["note"], prev["id"]))


def update_character_status(db: DB, pid: int, name: str, status: str, chapter_no: int) -> None:
    if not name or not status:
        return
    db.ex("UPDATE character SET status=?, last_chapter=?, updated_at=? WHERE project_id=? AND name=?",
          (status, chapter_no, now(), pid, name))


def add_relation(db: DB, pid: int, a: str, b: str, kind: str, strength: int,
                 note: str, chapter_no: int) -> None:
    if not a or not b:
        return
    ra = db.one("SELECT id FROM character WHERE project_id=? AND name=?", (pid, a))
    rb = db.one("SELECT id FROM character WHERE project_id=? AND name=?", (pid, b))
    if not ra or not rb or ra["id"] == rb["id"]:
        return
    aid, bid = sorted((ra["id"], rb["id"]))
    # Retain the existing latest-state projection for old reports and graph tools.
    # A legacy snapshot can establish only its recorded chapter.
    db.ex("""INSERT OR IGNORE INTO relation_history(project_id,a_id,b_id,chapter_no,kind,strength,note)
             SELECT project_id,a_id,b_id,COALESCE(chapter_no,0),kind,strength,note FROM relation
             WHERE project_id=? AND a_id=? AND b_id=? ORDER BY id""", (pid, aid, bid))
    prior = db.one("""SELECT * FROM relation_history WHERE project_id=? AND a_id=? AND b_id=?
                   AND chapter_no<=? ORDER BY chapter_no DESC LIMIT 1""", (pid, aid, bid, chapter_no))
    db.ex("""INSERT INTO relation_history(project_id,a_id,b_id,chapter_no,kind,strength,note)
             VALUES(?,?,?,?,?,?,?) ON CONFLICT(project_id,a_id,b_id,chapter_no)
             DO UPDATE SET kind=excluded.kind,strength=excluded.strength,note=excluded.note""",
          (pid, aid, bid, chapter_no, kind or (prior["kind"] if prior else "") or "关联",
           max(1, min(10, int(strength or 5))), note or (prior["note"] if prior else "")))
    _sync_relation(db, pid, aid, bid)


def _sync_relation(db: DB, pid: int, aid: int, bid: int) -> None:
    latest = db.one("""SELECT * FROM relation_history WHERE project_id=? AND a_id=? AND b_id=?
                    ORDER BY chapter_no DESC LIMIT 1""", (pid, aid, bid))
    rows = db.q("SELECT id FROM relation WHERE project_id=? AND a_id=? AND b_id=? ORDER BY id", (pid, aid, bid))
    if not latest:
        db.ex("DELETE FROM relation WHERE project_id=? AND a_id=? AND b_id=?", (pid, aid, bid))
        return
    if rows:
        db.ex("DELETE FROM relation WHERE project_id=? AND a_id=? AND b_id=? AND id<>?",
              (pid, aid, bid, rows[0]["id"]))
        db.ex("UPDATE relation SET kind=?,strength=?,note=?,chapter_no=? WHERE id=?",
              (latest["kind"], latest["strength"], latest["note"], latest["chapter_no"], rows[0]["id"]))
    else:
        db.ex("INSERT INTO relation(project_id,a_id,b_id,kind,strength,note,chapter_no) VALUES(?,?,?,?,?,?,?)",
              (pid, aid, bid, latest["kind"], latest["strength"], latest["note"], latest["chapter_no"]))


def relations_before(db: DB, pid: int, cid: int, no: int) -> list:
    """Latest known relationship before chapter no; omit unrecoverable legacy history."""
    if db.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='relation_history'"):
        source = """SELECT project_id,a_id,b_id,chapter_no,kind,strength,note FROM relation_history
                    UNION ALL SELECT r.project_id,r.a_id,r.b_id,COALESCE(r.chapter_no,0),r.kind,r.strength,r.note
                    FROM relation r WHERE NOT EXISTS (SELECT 1 FROM relation_history h
                        WHERE h.project_id=r.project_id AND h.a_id=r.a_id AND h.b_id=r.b_id)"""
    else:
        source = "SELECT project_id,a_id,b_id,COALESCE(chapter_no,0) AS chapter_no,kind,strength,note FROM relation"
    return db.q(f"""WITH history AS ({source}), ranked AS (
                       SELECT *,ROW_NUMBER() OVER (PARTITION BY a_id,b_id ORDER BY chapter_no DESC,kind) AS rn
                       FROM history WHERE project_id=? AND (a_id=? OR b_id=?) AND chapter_no<?)
                   SELECT r.*,a.name AS an,b.name AS bn,a.first_chapter AS afc,b.first_chapter AS bfc
                   FROM ranked r JOIN character a ON a.id=r.a_id JOIN character b ON b.id=r.b_id
                   WHERE r.rn=1 ORDER BY r.strength DESC,r.a_id,r.b_id LIMIT 8""", (pid, cid, cid, no))


# ---------------- 世界观 ----------------

def upsert_world(db: DB, pid: int, data: dict, chapter_no: int) -> int | None:
    name = _s(data.get("name"), 60)
    if not name:
        return None
    cat = _s(data.get("category"), 20) or "concept"
    if cat not in WORLD_CATS:
        cat = "concept"
    detail = _s(data.get("detail"), 1200)
    rules = _s(data.get("rules"), 800)
    row = db.one("SELECT * FROM world_entry WHERE project_id=? AND name=?", (pid, name))
    if row:
        db.ex("""UPDATE world_entry SET category=?, detail=?, rules=?, importance=?, updated_at=? WHERE id=?""",
              (cat or row["category"], detail or row["detail"], rules or row["rules"],
               max(_i(data.get("importance"), row["importance"]), row["importance"]), now(), row["id"]))
        wid = row["id"]
    else:
        wid = db.ex("""INSERT INTO world_entry(project_id,category,name,aliases,detail,rules,importance,
                       first_chapter,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                    (pid, cat, name, _s(data.get("aliases"), 60), detail, rules,
                     _i(data.get("importance"), 3), chapter_no, now()))
    r = db.one("SELECT * FROM world_entry WHERE id=?", (wid,))
    index_chunk(db, pid, "world", wid, f"设定·{name}",
                f"{name}（{r['category']}）{r['detail']}\n规则：{r['rules']}", r["first_chapter"] or 0)
    return wid


# ---------------- 事件 / 时间线 ----------------

def add_event(db: DB, pid: int, data: dict, chapter_no: int) -> int | None:
    title = _s(data.get("title"), 80)
    if not title:
        return None
    # Match normalized stored content, not the non-unique event title.
    dup = db.one("""SELECT id FROM timeline_event
                 WHERE project_id=? AND chapter_no=? AND title=?
                 AND COALESCE(story_time,'')=? AND COALESCE(detail,'')=?
                 AND COALESCE(participants,'')=? AND COALESCE(location,'')=?
                 AND COALESCE(thread,'')=? ORDER BY id LIMIT 1""",
                 (pid, chapter_no, title, _s(data.get("story_time"), 60),
                  _s(data.get("detail"), 600), _s(data.get("participants"), 200),
                  _s(data.get("location"), 80), _s(data.get("thread"), 80)))
    if dup:
        return dup["id"]
    seq = (db.val("SELECT MAX(seq) FROM timeline_event WHERE project_id=? AND chapter_no=?",
                  (pid, chapter_no), 0) or 0) + 1
    eid = db.ex("""INSERT INTO timeline_event(project_id,chapter_no,seq,story_time,title,detail,
                   participants,location,thread,importance,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (pid, chapter_no, seq, _s(data.get("story_time"), 60), title,
                 _s(data.get("detail"), 600), _s(data.get("participants"), 200),
                 _s(data.get("location"), 80), _s(data.get("thread"), 80),
                 _i(data.get("importance"), 3), now()))
    index_chunk(db, pid, "event", eid, f"事件·{title}",
                f"{_s(data.get('story_time'))} {title} {_s(data.get('detail'))} "
                f"参与：{_s(data.get('participants'))}", chapter_no)
    return eid


# ---------------- 伏笔 ----------------

def _find_fs(db: DB, pid: int, code: str, title: str):
    if code:
        r = db.one("SELECT * FROM foreshadow WHERE project_id=? AND code=?", (pid, code))
        if r:
            return r
    if title:
        r = db.one("SELECT * FROM foreshadow WHERE project_id=? AND title=?", (pid, title))
        if r:
            return r
        for cand in db.q("SELECT * FROM foreshadow WHERE project_id=?", (pid,)):
            if title and (title in (cand["title"] or "") or (cand["title"] or "") in title):
                return cand
    return None


def plant_foreshadow(db: DB, pid: int, data: dict, chapter_no: int) -> str | None:
    title = _s(data.get("title"), 60)
    if not title:
        return None
    code = _s(data.get("code"), 20)
    row = _find_fs(db, pid, code, title)
    detail = _s(data.get("detail"), 400)
    if row:
        clues = DB.jloads(row["clues"], [])
        text = truncate(detail, 160) if detail else ""
        # clues 是 [{"ch","text"}]，拿字符串直接比永远不相等，会无限堆同样的线索
        if text and not any(c.get("ch") == chapter_no and c.get("text") == text for c in clues):
            clues.append({"ch": chapter_no, "text": text})
        db.ex("UPDATE foreshadow SET clues=?, status=?, importance=?, updated_at=? WHERE id=?",
              (json.dumps(clues, ensure_ascii=False),
               row["status"] if row["status"] == "resolved" or row["planted_chapter"] == chapter_no
               else "reinforced",
               max(_i(data.get("importance"), row["importance"]), row["importance"]), now(), row["id"]))
        return row["code"]
    code = code or next_fs_code(db, pid)
    clues = [{"ch": chapter_no, "text": truncate(detail, 160)}] if detail else []
    db.ex("""INSERT INTO foreshadow(project_id,code,title,detail,planted_chapter,planned_payoff,status,
             clues,payoff_chapter,payoff_note,importance,updated_at)
             VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
          (pid, code, title, detail, chapter_no, int(data.get("planned_payoff") or 0), "open",
           json.dumps(clues, ensure_ascii=False), 0, "", _i(data.get("importance"), 3), now()))
    return code


def touch_foreshadow(db: DB, pid: int, code: str, title: str, note: str, chapter_no: int) -> str | None:
    row = _find_fs(db, pid, code, title)
    if not row:
        return plant_foreshadow(db, pid, {"title": title or code, "detail": note}, chapter_no)
    clues = DB.jloads(row["clues"], [])
    text = truncate(note, 160) if note else ""
    # 同一章重跑 apply 时不能重复堆线索，否则台账会自己长出十几条一样的记录
    if text and any(c.get("ch") == chapter_no and c.get("text") == text for c in clues):
        return row["code"]
    if text:
        clues.append({"ch": chapter_no, "text": text})
    # 本章就是埋设章 → 保持 open；埋设之后才出现的新线索才算「推进」
    status = row["status"]
    if status != "resolved":
        status = "open" if row["planted_chapter"] == chapter_no else "reinforced"
    db.ex("UPDATE foreshadow SET clues=?, status=?, updated_at=? WHERE id=?",
          (json.dumps(clues, ensure_ascii=False), status, now(), row["id"]))
    return row["code"]


def resolve_foreshadow(db: DB, pid: int, code: str, title: str, note: str, chapter_no: int) -> str | None:
    row = _find_fs(db, pid, code, title)
    if not row:
        return None
    clues = DB.jloads(row["clues"], [])
    if note:
        text = f"回收：{truncate(note, 160)}"
        if not any(isinstance(c, dict) and c.get("ch") == chapter_no and c.get("text") == text for c in clues):
            clues.append({"ch": chapter_no, "text": text})
    db.ex("""UPDATE foreshadow SET status='resolved', payoff_chapter=?, payoff_note=?, clues=?, updated_at=?
             WHERE id=?""",
          (chapter_no, _s(note, 300), json.dumps(clues, ensure_ascii=False), now(), row["id"]))
    return row["code"]


def open_foreshadows(db: DB, pid: int, before_chapter: int | None = None) -> list:
    if before_chapter is None:
        return db.q("SELECT * FROM foreshadow WHERE project_id=? AND status IN ('open','reinforced') "
                    "ORDER BY importance DESC, planted_chapter", (pid,))
    rows = db.q("SELECT * FROM foreshadow WHERE project_id=? AND planted_chapter<? "
                "ORDER BY importance DESC, planted_chapter", (pid, before_chapter))
    historical = [foreshadow_before(r, before_chapter) for r in rows]
    return [r for r in historical if r and r["status"] in ("open", "reinforced")]


# ---------------- 章节应用 / 回滚 ----------------

def apply_extraction(db: DB, pid: int, no: int, data: dict) -> dict:
    """把一章的抽取结果写入所有记忆表。返回统计。"""
    stats = {"characters": 0, "new_characters": 0, "world": 0, "events": 0,
             "fs_planted": 0, "fs_touched": 0, "fs_resolved": 0, "flags": 0}
    existing = {r["name"] for r in db.q("SELECT name FROM character WHERE project_id=?", (pid,))}

    for c in data.get("characters") or []:
        if not isinstance(c, dict):
            continue
        name = _s(c.get("name"), 40)
        if not name:
            continue
        before = name in existing
        cid = upsert_character(db, pid, c, no)
        if cid:
            stats["characters"] += 1
            if not before and name not in existing:
                stats["new_characters"] += 1
            row = db.one("SELECT * FROM character WHERE id=?", (cid,))
            index_chunk(db, pid, "character", cid, f"人物·{row['name']}",
                        _character_blob(row), row["last_chapter"] or no)
            existing.add(row["name"])

    # 已有角色的状态更新（只更新动态字段）；不存在则按首次登场建档
    for u in data.get("character_updates") or []:
        if not isinstance(u, dict):
            continue
        name = _s(u.get("name"), 40)
        if not name:
            continue
        row = db.one("SELECT * FROM character WHERE project_id=? AND name=?", (pid, name))
        if not row:
            # 抽取模型常把首次登场的人写进 character_updates，
            # 只要有建档信息就补建，否则这位新人会永久消失。
            if any(u.get(k) for k in ("role", "appearance", "personality", "background")):
                cid = upsert_character(db, pid, u, no)
                if cid:
                    stats["characters"] += 1
                    stats["new_characters"] += 1
                    r = db.one("SELECT * FROM character WHERE id=?", (cid,))
                    index_chunk(db, pid, "character", cid, f"人物·{r['name']}",
                                _character_blob(r), r["last_chapter"] or no)
                    existing.add(r["name"])
            continue
        _touch_state(db, pid, row["id"], no, u)
        new_last = max(no, int(row["last_chapter"] or 0))
        if u.get("status"):
            db.ex("UPDATE character SET status=?, last_chapter=?, updated_at=? WHERE id=?",
                  (_s(u.get("status"), 20), new_last, now(), row["id"]))
        else:
            db.ex("UPDATE character SET last_chapter=?, updated_at=? WHERE id=?", (new_last, now(), row["id"]))

    for r in data.get("relations") or []:
        if isinstance(r, dict):
            add_relation(db, pid, _s(r.get("a"), 40), _s(r.get("b"), 40),
                         _s(r.get("kind"), 40), r.get("strength") or 5, _s(r.get("note"), 200), no)

    for w in data.get("world") or []:
        if isinstance(w, dict) and upsert_world(db, pid, w, no):
            stats["world"] += 1

    for e in data.get("events") or []:
        if isinstance(e, dict) and add_event(db, pid, e, no):
            stats["events"] += 1

    for f in data.get("foreshadow_planted") or []:
        if isinstance(f, dict):
            code = plant_foreshadow(db, pid, f, no)
            if code:
                stats["fs_planted"] += 1
    for f in data.get("foreshadow_touched") or []:
        if isinstance(f, dict):
            # 抽取模型有时写 note、有时写 detail，两个都认
            touch_foreshadow(db, pid, _s(f.get("code")), _s(f.get("title")),
                             _s(f.get("note") or f.get("detail")), no)
            stats["fs_touched"] += 1
    for f in data.get("foreshadow_resolved") or []:
        if isinstance(f, dict):
            if resolve_foreshadow(db, pid, _s(f.get("code")), _s(f.get("title")), _s(f.get("note")), no):
                stats["fs_resolved"] += 1

    if data.get("metrics"):
        from .profile import load_profile
        slug_row = db.one("SELECT slug FROM project WHERE id=?", (pid,))
        prof = load_profile(slug_row["slug"] if slug_row else "")
        ms = insight.record_metrics(db, pid, data.get("metrics"), no, prof.metric_rules, rank_scale=prof.rank_scale)
        stats["metrics"] = ms["metrics"]
        stats["flags"] += ms["flags"]

    for issue in data.get("continuity_issues") or []:
        if isinstance(issue, str) and issue.strip():
            issue = {"message": issue.strip(), "kind": "continuity", "severity": "mid"}
        if isinstance(issue, dict) and issue.get("message"):
            msg = _s(issue.get("message"), 400)
            dup = db.one("SELECT id FROM flag WHERE project_id=? AND chapter_no=? AND message=?",
                         (pid, no, msg))
            if dup:
                continue
            db.ex("""INSERT INTO flag(project_id,chapter_no,severity,kind,message,evidence,fix,resolved,created_at)
                     VALUES(?,?,?,?,?,?,?,0,?)""",
                  (pid, no, _s(issue.get("severity"), 10) or "mid", _s(issue.get("kind"), 20),
                   msg, _s(issue.get("evidence"), 400),
                   _s(issue.get("fix"), 400), now()))
            stats["flags"] += 1

    # 章节自身字段
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if ch is None:
        db.ex("""INSERT INTO chapter(project_id,no,title,status,created_at,updated_at)
                 VALUES(?,?,?,'drafted',?,?)""",
              (pid, no, _s(data.get("title"), 40), now(), now()))
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    summary = _s(data.get("summary"), 1200) or (ch["summary"] or "")
    hook = _s(data.get("hook"), 200) or (ch["hook"] or "")
    beats = data.get("beats") or DB.jloads(ch["beats"] or "[]", [])
    title = _s(data.get("title"), 40) or (ch["title"] or "")
    db.ex("""UPDATE chapter SET summary=?, hook=?, beats=?, title=?, updated_at=? WHERE project_id=? AND no=?""",
          (summary, hook, json.dumps(beats, ensure_ascii=False), title, now(), pid, no))
    ch_keys = ch.keys() if hasattr(ch, "keys") else ()
    if "extract_status" in ch_keys:
        cur_h = chapter_text_hash(ch)
        db.ex(
            "UPDATE chapter SET extract_status='done', extracted_hash=?, extract_error='', extract_json=? "
            "WHERE project_id=? AND no=?",
            (cur_h, json.dumps(data, ensure_ascii=False), pid, no),
        )
    db.ex(
        "UPDATE flag SET resolved=1 WHERE project_id=? AND chapter_no=? AND kind='抽取失败' AND resolved=0",
        (pid, no),
    )
    if summary:
        index_chunk(db, pid, "summary", ch["id"], f"第{no}章摘要", summary, no)
    db.touch_project(pid)
    return stats


_EXTRACT_LIST_FIELDS = (
    "characters", "character_updates", "relations", "world", "events",
    "foreshadow_planted", "foreshadow_touched", "foreshadow_resolved",
    "metrics", "continuity_issues", "beats",
)
_EXTRACT_ANY_FIELDS = _EXTRACT_LIST_FIELDS + ("summary", "hook", "title")


def validate_extraction(
    db: DB,
    pid: int,
    no: int,
    data: dict,
    *,
    text: str | None = None,
    expected_hash: str = "",
    slug: str = "",
    check_gate: bool = True,
) -> dict:
    """统一抽取前置校验（手动 apply / 自动 write / learn / 事务 revise 共用），动库前失败。"""
    if not isinstance(no, int) or no < 1:
        raise ExtractionError(f"无效章号：{no}（必须为正整数）")
    if not isinstance(data, dict) or not data:
        raise ExtractionError(f"第{no}章抽取结果为空或不是 JSON 对象")
    if not any(k in data and data.get(k) not in (None, "", []) for k in _EXTRACT_ANY_FIELDS):
        raise ExtractionError(f"第{no}章抽取结果缺少有效字段（至少需包含 summary/events/characters 等之一）")

    # 校验可选章号元数据（兼容老抽取文件无 chapter_no 字段）
    meta = data.get("_meta") if isinstance(data.get("_meta"), dict) else {}
    raw_ch = data.get("chapter_no") if data.get("chapter_no") is not None else (
        data.get("no") if data.get("no") is not None else meta.get("chapter_no")
    )
    if raw_ch is not None and str(raw_ch).strip() != "":
        try:
            declared_no = int(raw_ch)
        except (TypeError, ValueError) as exc:
            raise ExtractionError(f"抽取文件中的章号格式无效：{raw_ch}") from exc
        if declared_no != no:
            raise ExtractionError(f"抽取章号不匹配：目标为第{no}章，但抽取文件标注为第{declared_no}章")

    for field in _EXTRACT_LIST_FIELDS:
        if field in data and data[field] is not None and not isinstance(data[field], list):
            raise ExtractionError(f"第{no}章抽取字段 `{field}` 应为列表，实际为 {type(data[field]).__name__}")

    # 核对正文存在性与正文版本哈希
    if text is None:
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
        if not ch or not (ch["text"] or "").strip():
            raise ExtractionError(f"第{no}章在库中没有正文，无法写入抽取结果；请先收录正文")
        body_txt = ch["text"]
        cur_hash = chapter_text_hash(ch)
    else:
        body_txt = text
        if not (body_txt or "").strip():
            raise ExtractionError(f"第{no}章候选正文为空")
        cur_hash = text_digest(body_txt)

    if expected_hash and cur_hash != expected_hash:
        raise ConcurrencyError(
            f"第{no}章正文版本已变化（期望 {expected_hash}，当前 {cur_hash}），已阻止写入过时抽取"
        )
    declared_hash = (data.get("text_hash") or meta.get("text_hash") or "").strip()
    if declared_hash and declared_hash != cur_hash:
        raise ExtractionError(
            f"第{no}章抽取文件对应的正文版本（{declared_hash}）与当前正文（{cur_hash}）不匹配"
        )

    # 统一启用四大必查证据门禁（手动与自动共用）
    if check_gate:
        if not slug:
            row = db.one("SELECT slug FROM project WHERE id=?", (pid,))
            slug = row["slug"] if row else ""
        from .profile import load_profile
        if load_profile(slug).strict_four_checks:
            from . import scorer
            fc_issues = scorer.verify_four_checks(body_txt, data)
            if fc_issues:
                details = "；".join(f"[{i['code']}] {i['message']}" for i in fc_issues)
                raise ExtractionError(f"第{no}章抽取未通过四大必查逐字证据核验：{details}")

    return {"chapter_no": no, "text_hash": cur_hash}


def apply_extraction_checked(
    db: DB,
    pid: int,
    no: int,
    data: dict,
    *,
    expected_hash: str = "",
    slug: str = "",
    check_gate: bool = True,
    commit: bool = True,
) -> dict:
    """统一的抽取校验 + 原子入库入口（供 apply / write / auto / learn 共用）。"""
    validate_extraction(
        db, pid, no, data,
        expected_hash=expected_hash,
        slug=slug,
        check_gate=check_gate,
    )
    if commit:
        with db.transaction():
            return apply_extraction(db, pid, no, data)
    return apply_extraction(db, pid, no, data)


def _mark_summaries_stale(db: DB, pid: int, no: int) -> list[str]:
    """将覆盖到第 no 章的分层摘要（arc/global）标记为过期，防止下次继续进写作包。"""
    cols = {r["name"] for r in db.q("PRAGMA table_info(summary)")}
    rows = db.q(
        """SELECT id, level, key, covers_from, covers_to FROM summary
           WHERE project_id=? AND level IN ('arc', 'global')
             AND ((covers_from<=? AND covers_to>=?) OR (level='global' AND covers_to>=?))""",
        (pid, no, no, no),
    )
    marked: list[str] = []
    for r in rows:
        if "stale" in cols:
            db.ex("UPDATE summary SET stale=1 WHERE id=?", (r["id"],))
        marked.append(f"{r['level']}:{r['key']}({r['covers_from']}-{r['covers_to']})")
    return marked


def _recompute_character_last_chapters(db: DB, pid: int, char_ids: set[int] | None = None) -> None:
    """按全库剩余 character_state 精确重算人物最后出现章号，不忽略更晚章节状态。"""
    if char_ids is None:
        rows = db.q("SELECT id FROM character WHERE project_id=?", (pid,))
        ids = [int(r["id"]) for r in rows]
    else:
        ids = sorted(char_ids)
    for cid in ids:
        latest = db.val("SELECT MAX(chapter_no) FROM character_state WHERE character_id=?", (cid,), 0) or 0
        db.ex("UPDATE character SET last_chapter=? WHERE id=?", (int(latest), cid))


def _collect_downstream_impact(db: DB, pid: int, no: int, touched_char_ids: set[int], touched_fs_codes: set[str]) -> dict:
    """收集修改/撤回第 no 章后受影响的后续范围，供提示与按章重建使用。"""
    downstream = [
        int(r["no"])
        for r in db.q("SELECT no FROM chapter WHERE project_id=? AND no>? AND trim(text)<>'' ORDER BY no", (pid, no))
    ]
    affected_chars: list[str] = []
    if touched_char_ids:
        for cid in sorted(touched_char_ids):
            later = db.one(
                "SELECT 1 FROM character_state WHERE project_id=? AND character_id=? AND chapter_no>? LIMIT 1",
                (pid, cid, no),
            )
            if later:
                nm = db.val("SELECT name FROM character WHERE id=?", (cid,), "")
                if nm:
                    affected_chars.append(nm)
    affected_fs: list[str] = []
    for code in sorted(touched_fs_codes):
        row = db.one("SELECT code, clues, payoff_chapter FROM foreshadow WHERE project_id=? AND code=?", (pid, code))
        if not row:
            continue
        clues = DB.jloads(row["clues"], [])
        has_later = (int(row["payoff_chapter"] or 0) > no) or any(
            isinstance(c, dict) and int(c.get("ch") or 0) > no for c in clues
        )
        if has_later:
            affected_fs.append(code)
    return {
        "downstream_chapters": downstream,
        "affected_characters": affected_chars,
        "affected_foreshadows": affected_fs,
    }


def _clear_chapter_derived(db: DB, pid: int, no: int) -> tuple[dict, set[int], set[str]]:
    """清除第 no 章产生的全部派生记忆（不动 chapter.text，不 commit）。"""
    stats: dict = {}
    ev_rows = db.q("SELECT id FROM timeline_event WHERE project_id=? AND chapter_no=?", (pid, no))
    stats["events"] = len(ev_rows)
    for r in ev_rows:
        drop_chunk(db, pid, "event", r["id"])
    db.ex("DELETE FROM timeline_event WHERE project_id=? AND chapter_no=?", (pid, no))

    touched_fs: set[str] = set()
    fs = db.q("SELECT * FROM foreshadow WHERE project_id=? AND planted_chapter=?", (pid, no))
    for r in fs:
        touched_fs.add(r["code"])
        drop_chunk(db, pid, "foreshadow", r["id"])
    db.ex("DELETE FROM foreshadow WHERE project_id=? AND planted_chapter=?", (pid, no))
    stats["foreshadow_planted"] = len(fs)

    for r in db.q("SELECT * FROM foreshadow WHERE project_id=? AND payoff_chapter=?", (pid, no)):
        touched_fs.add(r["code"])
        clues = [c for c in DB.jloads(r["clues"], []) if isinstance(c, dict) and c.get("ch") != no]
        st = "reinforced" if any(int(c.get("ch") or 0) != int(r["planted_chapter"] or 0) for c in clues) else "open"
        db.ex("UPDATE foreshadow SET status=?, payoff_chapter=0, payoff_note='', clues=? WHERE id=?",
              (st, json.dumps(clues, ensure_ascii=False), r["id"]))
        drop_chunk(db, pid, "foreshadow", r["id"])
        index_chunk(db, pid, "foreshadow", r["id"], f"伏笔·{r['code']} {r['title']}",
                    f"{r['title']}：{r['detail']}", r["planted_chapter"])
    for r in db.q("SELECT * FROM foreshadow WHERE project_id=?", (pid,)):
        old_clues = DB.jloads(r["clues"], [])
        new_clues = [c for c in old_clues if isinstance(c, dict) and c.get("ch") != no]
        if len(new_clues) != len(old_clues):
            touched_fs.add(r["code"])
            st = "open" if (not new_clues and r["status"] == "reinforced") else r["status"]
            db.ex("UPDATE foreshadow SET clues=?, status=? WHERE id=?",
                  (json.dumps(new_clues, ensure_ascii=False), st, r["id"]))

    pairs = db.q("""SELECT a_id,b_id FROM relation_history WHERE project_id=? AND chapter_no=?
                   UNION SELECT a_id,b_id FROM relation WHERE project_id=? AND chapter_no=?""",
                 (pid, no, pid, no))
    db.ex("DELETE FROM relation_history WHERE project_id=? AND chapter_no=?", (pid, no))
    for pair in pairs:
        _sync_relation(db, pid, pair["a_id"], pair["b_id"])
    stats["relations"] = len(pairs)
    stats["metrics"] = insight.revert_metrics(db, pid, no)
    st_rows = db.q("SELECT character_id FROM character_state WHERE project_id=? AND chapter_no=?", (pid, no))
    touched_chars = {int(r["character_id"]) for r in st_rows}
    for r in db.q("SELECT id FROM character WHERE project_id=? AND last_chapter=?", (pid, no)):
        touched_chars.add(int(r["id"]))
    db.ex("DELETE FROM character_state WHERE project_id=? AND chapter_no=?", (pid, no))
    db.ex("DELETE FROM flag WHERE project_id=? AND chapter_no=?", (pid, no))
    stats["states"] = len(st_rows)
    return stats, touched_chars, touched_fs


def revert_chapter(db: DB, pid: int, no: int, *, clear_text: bool = True, commit: bool = True) -> dict:
    """回滚一章产生的全部派生记忆（默认清空正文转为待写状态），精确重算后续角色与受影响范围。"""
    def _do() -> dict:
        stats, touched_chars, touched_fs = _clear_chapter_derived(db, pid, no)
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
        if ch:
            if clear_text:
                ver = revisions.snapshot_chapter(db, pid, no, reason="before_revert")
                if ver:
                    stats["saved_version"] = ver
                drop_chunk(db, pid, "chapter", ch["id"])
                drop_chunk(db, pid, "summary", ch["id"])
                ch_keys = ch.keys()
                if "extract_status" in ch_keys:
                    db.ex(
                        "UPDATE chapter SET text='', summary='', beats='[]', hook='', word_count=0, "
                        "status='planned', text_hash='', extract_status='', extracted_hash='', "
                        "extract_error='', extract_json='' WHERE id=?",
                        (ch["id"],),
                    )
                else:
                    db.ex(
                        "UPDATE chapter SET text='', summary='', beats='[]', hook='', word_count=0, "
                        "status='planned' WHERE id=?",
                        (ch["id"],),
                    )
            else:
                drop_chunk(db, pid, "summary", ch["id"])
                ch_keys = ch.keys()
                if "extract_status" in ch_keys:
                    db.ex(
                        "UPDATE chapter SET summary='', beats='[]', hook='', extract_status='pending', "
                        "extracted_hash='', extract_error='' WHERE id=?",
                        (ch["id"],),
                    )
                else:
                    db.ex("UPDATE chapter SET summary='', beats='[]', hook='' WHERE id=?", (ch["id"],))
        # 精确按全库剩余 character_state 重算 last_chapter，避免回退后续章节已有状态
        _recompute_character_last_chapters(db, pid, touched_chars)
        stale_sums = _mark_summaries_stale(db, pid, no)
        impact = _collect_downstream_impact(db, pid, no, touched_chars, touched_fs)
        impact["stale_summaries"] = stale_sums
        stats["affected"] = impact
        return stats

    if commit:
        with db.transaction():
            return _do()
    return _do()


def revise_chapter_atomic(
    db: DB,
    pid: int,
    no: int,
    raw_text: str,
    extract_data: dict,
    *,
    title: str = "",
    expected_hash: str | None = None,
    slug: str = "",
    check_gate: bool = True,
    min_score: int = 88,
    no_v1_check: bool = False,
    reason: str = "before_revise",
) -> dict:
    """在单事务中原子切换章节正文与派生记忆（模型调用与规则校验全部在事务外完成）。"""
    if not isinstance(no, int) or no < 1:
        raise ExtractionError(f"无效章号：{no}")
    text = clean(raw_text)
    if not text.strip():
        raise ExtractionError(f"第{no}章候选正文为空")

    m = re.match(r"^\s*#*\s*第[零一二三四五六七八九十百千\d]+[章回]\s*(.*)$", (raw_text or "").split("\n", 1)[0])
    parsed_title = m.group(1).strip()[:40] if (m and m.group(1).strip()) else ""
    ch_pre = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    final_title = title or parsed_title or (ch_pre["title"] if ch_pre else "") or f"第{no}章"
    if not slug:
        row = db.one("SELECT slug FROM project WHERE id=?", (pid,))
        slug = row["slug"] if row else ""

    # 1) 事务外执行评分门禁与抽取校验
    score_report = None
    if check_gate:
        from . import scorer
        from .profile import load_profile, load_v1_reference
        outline_dict = DB.jloads(ch_pre["outline"], {}) if ch_pre else {}
        prev_rows = db.q(
            "SELECT no, title, text FROM chapter WHERE project_id=? AND no>=? AND no<? AND text<>'' ORDER BY no",
            (pid, max(1, no - 5), no),
        )
        prev_texts = [(int(r["no"]), f"# 第{r['no']}章 {r['title']}\n\n{r['text']}") for r in prev_rows]
        has_hdr = (raw_text or "").lstrip().startswith("#")
        full_raw = raw_text if has_hdr else f"# 第{no}章 {final_title}\n\n{raw_text}"
        v1_ref = "" if no_v1_check else load_v1_reference(load_profile(slug), no)
        dead_rows = db.q(
            "SELECT name FROM character WHERE project_id=? AND status='dead' AND last_chapter>0 AND last_chapter<?",
            (pid, no),
        )
        dead_names = [r["name"] for r in dead_rows]
        score_report = scorer.score_chapter(
            full_raw, slug=slug, chapter_no=no, outline=outline_dict, prev_texts=prev_texts,
            min_score=min_score, has_header=True, v1_reference_text=v1_ref, dead_characters=dead_names,
        )
        if not score_report["passed"]:
            raise ExtractionError(
                f"第{no}章未通过质量门禁（{score_report['score']}/{min_score}分，红线 {len(score_report['vetoes'])} 条）"
            )

    new_hash = text_digest(text)
    validate_extraction(db, pid, no, extract_data, text=text, slug=slug, check_gate=check_gate)

    # 2) 单事务内：并发核验旧版 → 留存历史版 → 清旧派生 → 写新正文 → 写新抽取 → 标过期摘要
    with db.transaction():
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
        cur_hash = chapter_text_hash(ch)
        if expected_hash is not None and cur_hash != expected_hash:
            raise ConcurrencyError(
                f"第{no}章正文在提交前已被其他操作修改（期望 {expected_hash}，当前 {cur_hash}），事务已取消"
            )
        saved_ver = None
        if ch and (ch["text"] or "").strip() and ch["text"] != text:
            saved_ver = revisions.snapshot_chapter(db, pid, no, reason=reason)
        _, touched_chars, touched_fs = _clear_chapter_derived(db, pid, no)

        if ch is None:
            db.ex(
                """INSERT INTO chapter(project_id,no,title,status,text,word_count,text_hash,
                   extract_status,extracted_hash,extract_error,created_at,updated_at)
                   VALUES(?,?,?,'drafted',?,?,?,'pending','','',?,?)""",
                (pid, no, final_title, text, word_count(text), new_hash, now(), now()),
            )
            ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
        else:
            st = "final" if ch["status"] == "final" else "drafted"
            db.ex(
                "UPDATE chapter SET text=?, title=?, word_count=?, status=?, text_hash=?, "
                "extract_status='pending', extracted_hash='', extract_error='', updated_at=? WHERE id=?",
                (text, final_title, word_count(text), st, new_hash, now(), ch["id"]),
            )
        index_chunk(db, pid, "chapter", ch["id"], f"第{no}章 {final_title}", text, no, split=True)
        stats = apply_extraction(db, pid, no, extract_data)
        # 重算受影响人物的 last_chapter（确保保留更晚章节的状态）
        _recompute_character_last_chapters(db, pid, touched_chars)
        stale_sums = _mark_summaries_stale(db, pid, no)
        impact = _collect_downstream_impact(db, pid, no, touched_chars, touched_fs)
        impact["stale_summaries"] = stale_sums

    return {
        "no": no,
        "title": final_title,
        "word_count": word_count(text),
        "text_hash": new_hash,
        "saved_version": saved_ver,
        "stats": stats,
        "affected": impact,
        "score_report": score_report,
    }


def rebuild_from_chapter(
    db: DB,
    pid: int,
    start_no: int,
    *,
    llm=None,
    project=None,
    cfg: dict | None = None,
    reextract: bool = False,
) -> dict:
    """从第 start_no 章起按章重建派生记忆与过期摘要，完整保留所有后续章节原文。"""
    from . import agents
    from .context import render_outline

    rows = db.q(
        "SELECT * FROM chapter WHERE project_id=? AND no>=? AND trim(text)<>'' ORDER BY no",
        (pid, int(start_no)),
    )
    rebuilt: list[int] = []
    skipped: list[int] = []
    for r in rows:
        no = int(r["no"])
        data = None
        if not reextract and "extract_json" in r.keys() and (r["extract_json"] or "").strip():
            cached = DB.jloads(r["extract_json"], {})
            if isinstance(cached, dict) and cached:
                data = cached
        if data is None and llm is not None and project is not None:
            outline_text = render_outline(DB.jloads(r["outline"], {}))
            data = agents.extract(llm, db, pid, project, no, outline_text, r["text"])
        if not data:
            skipped.append(no)
            continue
        validate_extraction(db, pid, no, data, text=r["text"], check_gate=False)
        with db.transaction():
            _, touched_chars, _ = _clear_chapter_derived(db, pid, no)
            apply_extraction(db, pid, no, data)
            _recompute_character_last_chapters(db, pid, touched_chars)
        rebuilt.append(no)
        if cfg is not None:
            agents.rollup_summaries(db, pid, no, llm, cfg)
    return {"rebuilt": rebuilt, "skipped": skipped}


def save_chapter_text(db: DB, pid: int, no: int, text: str, title: str = "",
                      *, commit: bool = True) -> str:
    """保存正文并建立检索索引；正文变化时自动将抽取状态置为 pending。返回正文哈希。"""
    h = text_digest(text)
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if ch is None:
        db.ex("""INSERT INTO chapter(project_id,no,title,status,text,word_count,text_hash,
                 extract_status,extracted_hash,extract_error,created_at,updated_at)
                 VALUES(?,?,?,'drafted',?,?,?,'pending','','',?,?)""",
              (pid, no, title, text, word_count(text), h, now(), now()))
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    else:
        changed = (ch["text"] or "") != text
        if (ch["text"] or "").strip() and changed:
            revisions.snapshot_chapter(db, pid, no, reason="overwrite")
        st = "final" if ch["status"] == "final" else "drafted"
        ch_keys = ch.keys()
        if "extract_status" in ch_keys:
            ext_st = "pending" if changed else (ch["extract_status"] or "pending")
            ext_h = "" if changed else (ch["extracted_hash"] or "")
            db.ex(
                "UPDATE chapter SET text=?, title=?, word_count=?, status=?, text_hash=?, "
                "extract_status=?, extracted_hash=?, extract_error='', updated_at=? WHERE id=?",
                (text, title or ch["title"], word_count(text), st, h, ext_st, ext_h, now(), ch["id"]),
            )
        else:
            db.ex("UPDATE chapter SET text=?, title=?, word_count=?, status=?, updated_at=? WHERE id=?",
                  (text, title or ch["title"], word_count(text), st, now(), ch["id"]))
    index_chunk(db, pid, "chapter", ch["id"], f"第{no}章 {title or ch['title']}", text, no, split=True)
    if commit:
        db.commit()
    return h


# ---------------- 设定导入（开书前一次性建库，无需正文） ----------------

def seed_bible(db: DB, pid: int, data: dict) -> dict:
    """把故事圣经 JSON 写进各类记忆表。可重复执行（upsert）。"""
    from .memory import reindex_all

    stats = {"volumes": 0, "characters": 0, "world": 0, "foreshadows": 0, "relations": 0, "events": 0}

    book = data.get("book") or {}
    if book:
        sets, args = [], []
        for k in ("title", "genre", "premise", "style", "pov", "platform"):
            if book.get(k):
                sets.append(f"{k}=?")
                args.append(_s(book[k], 2000))
        if book.get("target_words"):
            sets.append("target_words=?")
            args.append(int(book["target_words"]))
        if book.get("tone"):
            sets.append("tone=?")
            args.append(json.dumps(book["tone"], ensure_ascii=False))
        if sets:
            args.append(now())
            args.append(pid)
            db.ex(f"UPDATE project SET {', '.join(sets)}, updated_at=? WHERE id=?", args)

    for v in (data.get("volumes") or []):
        if not isinstance(v, dict):
            continue
        no = int(v.get("no") or 0)
        if not no:
            continue
        db.ex("""INSERT INTO volume(project_id,no,title,theme,from_ch,to_ch,synopsis,status,updated_at)
                 VALUES(?,?,?,?,?,?,?,?,?)
                 ON CONFLICT(project_id,no) DO UPDATE SET title=excluded.title, theme=excluded.theme,
                 from_ch=excluded.from_ch, to_ch=excluded.to_ch, synopsis=excluded.synopsis,
                 status=excluded.status, updated_at=excluded.updated_at""",
              (pid, no, _s(v.get("title"), 40), _s(v.get("theme"), 400),
               int(v.get("from_ch") or 0), int(v.get("to_ch") or 0),
               _s(v.get("synopsis"), 2000), _s(v.get("status"), 20) or "planned", now()))
        stats["volumes"] += 1

    for c in (data.get("characters") or []):
        if isinstance(c, dict) and upsert_character(db, pid, c, 0):
            stats["characters"] += 1

    for w in (data.get("world") or []):
        if isinstance(w, dict) and upsert_world(db, pid, w, 0):
            stats["world"] += 1

    for r in (data.get("relations") or []):
        if not isinstance(r, dict):
            continue
        add_relation(db, pid, _s(r.get("a")), _s(r.get("b")), _s(r.get("kind"), 40),
                     _i(r.get("strength"), 5), _s(r.get("note"), 300), 0)
    stats["relations"] = db.val("SELECT COUNT(*) FROM relation WHERE project_id=?", (pid,), 0) or 0

    for e in (data.get("events") or []):
        if isinstance(e, dict) and add_event(db, pid, e, int(e.get("chapter_no") or 0)):
            stats["events"] += 1

    for f in (data.get("foreshadows") or []):
        if not isinstance(f, dict):
            continue
        code = _s(f.get("code"), 20)
        title = _s(f.get("title"), 60)
        if not title:
            continue
        row = _find_fs(db, pid, code, title)
        if row:
            db.ex("""UPDATE foreshadow SET detail=?, planned_payoff=?, importance=?, status=?, updated_at=?
                     WHERE id=?""",
                  (_s(f.get("detail"), 500), int(f.get("planned_payoff") or 0),
                   _i(f.get("importance"), 3), _s(f.get("status"), 20) or row["status"], now(), row["id"]))
        else:
            db.ex("""INSERT INTO foreshadow(project_id,code,title,detail,planted_chapter,planned_payoff,
                     status,clues,payoff_chapter,payoff_note,importance,updated_at)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (pid, code or next_fs_code(db, pid), title, _s(f.get("detail"), 500),
                   int(f.get("planted_chapter") or 0), int(f.get("planned_payoff") or 0),
                   _s(f.get("status"), 20) or "open", "[]", 0, "",
                   _i(f.get("importance"), 3), now()))
        stats["foreshadows"] += 1

    db.commit()
    reindex_all(db, pid)
    db.commit()
    db.log(pid, "seed", f"设定导入：{stats}")
    return stats
