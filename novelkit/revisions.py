"""章节版本历史（history / diff / rollback）与章节批注清单（note）。

设计原则：
- 覆盖或回滚章节正文前自动留存旧版到 `chapter_version`，正文完全相同则不重复留存。
- 批注（note）独立于一致性问题（flag）：flag 是机器/审查检出的冲突，note 是作者/编辑的修改待办与灵感。
"""
from __future__ import annotations

import difflib
from typing import Any

from .db import DB, now
from .textutil import truncate, word_count


# ---------------- 章节版本历史 ----------------

def snapshot_chapter(db: DB, pid: int, no: int, reason: str = "overwrite") -> int | None:
    """把当前 chapter 里的非空正文存为新版本；与最新历史版本内容完全相同则跳过。返回版本号或 None。"""
    ch = db.one("SELECT title, text FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if not ch or not (ch["text"] or "").strip():
        return None
    text = ch["text"]
    title = ch["title"] or ""
    last = db.one(
        "SELECT ver, title, text FROM chapter_version WHERE project_id=? AND chapter_no=? ORDER BY ver DESC LIMIT 1",
        (pid, no),
    )
    if last and last["text"] == text and (last["title"] or "") == title:
        return None
    ver = (int(last["ver"]) if last else 0) + 1
    db.ex(
        """INSERT INTO chapter_version(project_id,chapter_no,ver,title,text,word_count,reason,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (pid, no, ver, title, text, word_count(text), reason[:40], now()),
    )
    return ver


def list_versions(db: DB, pid: int, no: int) -> list:
    return db.q(
        "SELECT id, ver, title, word_count, reason, created_at FROM chapter_version "
        "WHERE project_id=? AND chapter_no=? ORDER BY ver DESC",
        (pid, no),
    )


def get_version(db: DB, pid: int, no: int, ver: int):
    return db.one(
        "SELECT * FROM chapter_version WHERE project_id=? AND chapter_no=? AND ver=?",
        (pid, no, ver),
    )


def render_history(db: DB, pid: int, no: int) -> str:
    ch = db.one("SELECT title, word_count, status, updated_at FROM chapter WHERE project_id=? AND no=?", (pid, no))
    rows = list_versions(db, pid, no)
    out = [f"第{no}章版本历史"]
    if ch and ch["word_count"]:
        out.append(f"  [当前] 《{ch['title'] or '无题'}》 {ch['word_count']}字  ({ch['status']})  {ch['updated_at']}")
    else:
        out.append("  [当前] （空正文）")
    if not rows:
        out.append("  还没有历史版本（覆盖重写或 revert 时会自动留存旧版）。")
        return "\n".join(out)
    for r in rows:
        out.append(
            f"  v{r['ver']:<3d} 《{r['title'] or '无题'}》 {r['word_count']}字  [{r['reason'] or '-'}]  {r['created_at']}"
        )
    return "\n".join(out)


def _split_lines(text: str) -> list[str]:
    return (text or "").replace("\r\n", "\n").splitlines()


def diff_chapter(db: DB, pid: int, no: int, v_from: int = 0, v_to: int = 0) -> str:
    """对比两个版本。v_to=0 表示当前正文；v_from=0 表示最新一条历史版本。"""
    rows = list_versions(db, pid, no)
    if not rows:
        return f"第{no}章没有历史版本可对比。"
    if not v_from:
        v_from = int(rows[0]["ver"])
    src = get_version(db, pid, no, v_from)
    if not src:
        raise ValueError(f"第{no}章不存在版本 v{v_from}")
    from_label = f"v{v_from} ({src['created_at']})"
    from_text = src["text"] or ""

    if v_to:
        dst = get_version(db, pid, no, v_to)
        if not dst:
            raise ValueError(f"第{no}章不存在版本 v{v_to}")
        to_label = f"v{v_to} ({dst['created_at']})"
        to_text = dst["text"] or ""
    else:
        ch = db.one("SELECT text, updated_at FROM chapter WHERE project_id=? AND no=?", (pid, no))
        to_label = f"当前 ({ch['updated_at'] if ch else '-'})"
        to_text = (ch["text"] if ch else "") or ""

    diff = list(difflib.unified_diff(
        _split_lines(from_text),
        _split_lines(to_text),
        fromfile=from_label,
        tofile=to_label,
        lineterm="",
        n=2,
    ))
    if not diff:
        return f"{from_label} 与 {to_label} 正文完全一致。"
    return "\n".join(diff)


def rollback_version(db: DB, pid: int, no: int, ver: int) -> dict[str, Any]:
    """把第 no 章正文恢复到历史版本 ver（先自动把当前正文存一版 before_rollback）。"""
    target = get_version(db, pid, no, ver)
    if not target:
        raise ValueError(f"第{no}章不存在版本 v{ver}")
    saved = snapshot_chapter(db, pid, no, reason="before_rollback")
    text = target["text"] or ""
    title = target["title"] or ""
    ch = db.one("SELECT id, status FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if ch is None:
        db.ex(
            """INSERT INTO chapter(project_id,no,title,status,text,word_count,created_at,updated_at)
               VALUES(?,?,?,'drafted',?,?,?,?)""",
            (pid, no, title, text, word_count(text), now(), now()),
        )
        ch = db.one("SELECT id FROM chapter WHERE project_id=? AND no=?", (pid, no))
    else:
        st = "final" if ch["status"] == "final" else "drafted"
        db.ex(
            "UPDATE chapter SET text=?, title=?, word_count=?, status=?, updated_at=? WHERE id=?",
            (text, title, word_count(text), st, now(), ch["id"]),
        )
    from .memory import index_chunk
    index_chunk(db, pid, "chapter", ch["id"], f"第{no}章 {title}", text, no, split=True)
    db.commit()
    return {"restored_ver": ver, "saved_current_as": saved, "title": title, "word_count": word_count(text)}


# ---------------- 批注清单 ----------------

VALID_NOTE_KINDS = ("todo", "doubt", "polish", "foreshadow", "idea", "feedback")


def add_note(db: DB, pid: int, content: str, chapter_no: int = 0, kind: str = "todo") -> int:
    content = (content or "").strip()
    if not content:
        raise ValueError("批注内容不能为空")
    kind = (kind or "todo").strip().lower()
    if kind not in VALID_NOTE_KINDS:
        kind = "todo"
    nid = db.ex(
        """INSERT INTO note(project_id,chapter_no,kind,content,status,created_at,resolved_at)
           VALUES(?,?,?,?,'open',?,'')""",
        (pid, int(chapter_no or 0), kind, content[:600], now()),
    )
    if kind == "idea":
        from .memory import index_chunk
        index_chunk(db, pid, "idea", nid, f"灵感#{nid}", content[:600], int(chapter_no or 0))
    db.commit()
    return nid


def list_notes(db: DB, pid: int, chapter_no: int = 0, include_done: bool = False) -> list:
    sql = "SELECT * FROM note WHERE project_id=?"
    args: list = [pid]
    if chapter_no:
        sql += " AND chapter_no=?"
        args.append(int(chapter_no))
    if not include_done:
        sql += " AND status='open'"
    return db.q(sql + " ORDER BY status DESC, chapter_no ASC, id ASC", args)


def resolve_note(db: DB, pid: int, note_id: int) -> bool:
    row = db.one("SELECT id FROM note WHERE project_id=? AND id=?", (pid, note_id))
    if not row:
        return False
    db.ex("UPDATE note SET status='done', resolved_at=? WHERE id=?", (now(), note_id))
    from .memory import drop_chunk
    drop_chunk(db, pid, "idea", note_id)
    db.commit()
    return True


def delete_note(db: DB, pid: int, note_id: int) -> bool:
    row = db.one("SELECT id FROM note WHERE project_id=? AND id=?", (pid, note_id))
    if not row:
        return False
    db.ex("DELETE FROM note WHERE id=?", (note_id,))
    from .memory import drop_chunk
    drop_chunk(db, pid, "idea", note_id)
    db.commit()
    return True


def render_notes(db: DB, pid: int, chapter_no: int = 0, include_done: bool = False) -> str:
    rows = list_notes(db, pid, chapter_no, include_done)
    if not rows:
        return "没有未处理的批注。" if not include_done else "还没有批注记录。"
    kind_cn = {"todo": "待改", "doubt": "存疑", "polish": "润色", "foreshadow": "伏笔", "idea": "灵感", "feedback": "读者反馈"}
    out = []
    for r in rows:
        mark = "✓" if r["status"] == "done" else "○"
        where = f"第{r['chapter_no']}章" if r["chapter_no"] else "全书"
        out.append(f"  {mark} #{r['id']} [{where}｜{kind_cn.get(r['kind'], r['kind'])}] {truncate(r['content'], 90)}")
    return "\n".join(out)
