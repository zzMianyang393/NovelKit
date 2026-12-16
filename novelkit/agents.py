"""智能体：规划 / 写作 / 审稿 / 抽取 / 问答。"""
from __future__ import annotations

import json
import re

from . import prompts as P
from .db import DB, now
from .knowledge import open_foreshadows
from .llm import BaseLLM, LLMError
from .textutil import clean, truncate, word_count


# ---------------- 规划 ----------------

def store_outline(db: DB, pid: int, chapters: list, start: int | None = None) -> list[dict]:
    """把大纲（无论来自模型还是外部文件）写进 chapter 表。"""
    if not isinstance(chapters, list) or not chapters:
        raise RuntimeError("大纲为空：需要一个 chapters 列表")
    last = db.val("SELECT MAX(no) FROM chapter WHERE project_id=?", (pid,), 0) or 0
    start = int(start or last + 1)
    out = []
    for i, c in enumerate(chapters):
        if not isinstance(c, dict):
            continue
        try:
            no = int(c.get("no") or start + i)
        except (TypeError, ValueError):
            no = start + i
        outline = {k: c.get(k) for k in ("goal", "conflict", "turn", "hook", "characters",
                                         "threads", "foreshadow_plant", "foreshadow_payoff",
                                         "scenes", "tension", "beat_type", "notes")}
        outline = {k: v for k, v in outline.items() if v}
        title = str(c.get("title") or f"第{no}章")[:40]
        vno = c.get("volume_no")
        if not vno:
            v = db.one("""SELECT no FROM volume WHERE project_id=? AND from_ch>0 AND ? BETWEEN from_ch AND to_ch
                          ORDER BY no LIMIT 1""", (pid, no))
            vno = v["no"] if v else 0
        row = db.one("SELECT id FROM chapter WHERE project_id=? AND no=?", (pid, no))
        if row:
            db.ex("UPDATE chapter SET title=?, outline=?, arc=?, volume_no=?, updated_at=? WHERE id=?",
                  (title, DB.jdumps(outline), str(c.get("arc") or "")[:40], int(vno or 0), now(), row["id"]))
        else:
            db.ex("""INSERT INTO chapter(project_id,no,title,status,arc,volume_no,outline,created_at,updated_at)
                     VALUES(?,?,?,'planned',?,?,?,?,?)""",
                  (pid, no, title, str(c.get("arc") or "")[:40], int(vno or 0),
                   DB.jdumps(outline), now(), now()))
        out.append({"no": no, "title": title, "arc": c.get("arc") or "",
                    "volume_no": int(vno or 0), "outline": outline})

    arcs = []
    for c in out:
        if c["arc"] and c["arc"] not in arcs:
            arcs.append(c["arc"])
    if arcs:
        prev = db.one("SELECT content FROM summary WHERE project_id=? AND level='plan' AND key='main'", (pid,))
        keep = []
        for ln in (prev["content"] if prev else "").split("\n"):
            ln = ln.strip()
            if not ln or ln.startswith("阶段规划："):
                continue
            # 同一章区间重复导入时覆盖，不叠加
            if re.match(rf"^第\s*{start}\s*-\s*{start + len(out) - 1}\s*章：", ln):
                continue
            keep.append(ln)
        keep.append(f"第{start}-{start + len(out) - 1}章：" + " → ".join(arcs))
        body = "\n".join(keep)
        db.ex("""INSERT INTO summary(project_id,level,key,content,covers_from,covers_to,updated_at)
                 VALUES(?,'plan','main',?,?,?,?)
                 ON CONFLICT(project_id,level,key) DO UPDATE SET content=excluded.content,
                 covers_to=excluded.covers_to, updated_at=excluded.updated_at""",
              (pid, truncate(body, 1500), start, start + len(out) - 1, now()))
    db.commit()
    db.log(pid, "plan", f"第{start}-{start + len(out) - 1}章大纲入库（{len(out)} 章）")
    return out


def plan_prompt(db: DB, pid: int, project, count: int, start_no: int | None = None) -> tuple[str, str]:
    """生成规划指令（供外部模型/人工代跑）。"""
    last = db.val("SELECT MAX(no) FROM chapter WHERE project_id=?", (pid,), 0) or 0
    start = int(start_no or last + 1)
    existing_rows = db.q("""SELECT no,title,outline FROM chapter WHERE project_id=? AND no<?
                            ORDER BY no DESC LIMIT 12""", (pid, start))
    existing = []
    for r in reversed(existing_rows):
        o = DB.jloads(r["outline"], {})
        existing.append(f"第{r['no']}章《{r['title']}》：{o.get('goal', '')}｜钩子：{o.get('hook', '')}")
    fs = open_foreshadows(db, pid)
    open_fs = "\n".join(f"{f['code']}《{f['title']}》第{f['planted_chapter']}章埋" for f in fs[:10])
    return P.PLAN_SYS, P.plan_user(project, start, count, "\n".join(existing), open_fs)


def generate_outline(db: DB, pid: int, llm: BaseLLM, project, count: int,
                     start_no: int | None = None) -> list[dict]:
    system, user = plan_prompt(db, pid, project, count, start_no)
    data = llm.json(system, user, task="plan")
    chapters = data.get("chapters") if isinstance(data, dict) else data
    if not isinstance(chapters, list) or not chapters:
        raise RuntimeError("大纲生成失败：模型未返回 chapters 列表")
    return store_outline(db, pid, chapters[:count], start_no)


# ---------------- 写作 ----------------

def write(llm: BaseLLM, ctx: dict, stream: bool = True, extra: str = "") -> str:
    user = P.writer_user(ctx)
    if extra:
        user += "\n\n【补充要求】\n" + extra
    raw = llm.text(P.WRITER_SYS, user, task="write", stream=stream)
    return clean(raw)


def revise(llm: BaseLLM, ctx: dict, text: str, issues: list[dict], stream: bool = True) -> str:
    fix = "\n".join(f"- [{i.get('severity')}] {i.get('message')}（依据：{i.get('evidence', '')}；建议：{i.get('fix', '')}）"
                    for i in issues)
    extra = f"""你上一稿存在以下问题，请重写全章，保持原有情节推进，但修正这些问题。
不要提及“修改”“上一稿”，直接给出修改后的完整正文。

{fix}"""
    user = P.writer_user(ctx) + "\n\n【上一稿正文】\n" + text + "\n\n【必须修正的问题】\n" + fix
    raw = llm.text(P.WRITER_SYS, user, task="revise", stream=stream)
    return clean(raw)


# ---------------- 审稿 ----------------

def critique(llm: BaseLLM, ctx_summary: str, text: str) -> list[dict]:
    try:
        data = llm.json(P.CRITIC_SYS, P.critic_user(ctx_summary, text), task="critique")
    except Exception as e:
        # An unavailable reviewer is not a clean review. Never silently approve a draft.
        raise LLMError(f"一致性审稿调用失败：{e}") from e
    issues = data.get("issues") if isinstance(data, dict) else data
    if not isinstance(issues, list):
        raise LLMError("一致性审稿结果无效：issues 必须为列表")
    out = []
    for i in issues:
        if not isinstance(i, dict) or not isinstance(i.get("message"), str) or not i["message"].strip():
            raise LLMError("一致性审稿结果无效：问题项缺少有效的 message")
        sev = str(i.get("severity", "mid")).lower()
        if sev not in ("high", "mid", "low"):
            sev = "mid"
        out.append({"severity": sev, "kind": str(i.get("kind", ""))[:20],
                    "message": str(i["message"])[:400], "evidence": str(i.get("evidence", ""))[:300],
                    "fix": str(i.get("fix", ""))[:300]})
    return out


# ---------------- 抽取 ----------------

def extract_prompt(db: DB, pid: int, project, no: int, outline_text: str, text: str) -> tuple[str, str]:
    known = db.q("SELECT name,role,aliases,status FROM character WHERE project_id=? ORDER BY importance DESC LIMIT 30",
                 (pid,))
    known_characters = "\n".join(
        f"- {r['name']}｜{r['role'] or ''}｜{r['status'] or ''}" + (f"｜别名：{r['aliases']}" if r["aliases"] else "")
        for r in known)
    fs = db.q("SELECT code,title,status FROM foreshadow WHERE project_id=?", (pid,))
    fs_list = "\n".join(f"- {r['code']}｜{r['title']}｜{r['status']}" for r in fs[:40])
    world = db.q("SELECT name,category FROM world_entry WHERE project_id=? ORDER BY importance DESC LIMIT 40", (pid,))
    world_list = "\n".join(f"- {r['name']}（{r['category']}）" for r in world)
    prev = db.val("SELECT summary FROM chapter WHERE project_id=? AND no=?", (pid, no - 1), "") or ""

    meta = {"title": project["title"], "no": no, "outline_text": outline_text,
            "known_characters": known_characters, "known_foreshadows": fs_list,
            "known_world": world_list, "prev_summary": prev}
    return P.EXTRACT_SYS, P.extract_user(meta, text)


def extract(llm: BaseLLM, db: DB, pid: int, project, no: int, outline_text: str,
            text: str) -> dict:
    system, user = extract_prompt(db, pid, project, no, outline_text, text)
    data = llm.json(system, user, task="extract")
    if isinstance(data, list):          # 少数模型会直接返回数组
        data = {"events": data}
    if not isinstance(data, dict):
        raise RuntimeError("抽取结果格式异常")
    return data


# ---------------- 问答 ----------------

def ask(llm: BaseLLM, question: str, hits) -> str:
    from .memory import render_hits
    body = render_hits(hits, 500)
    return llm.text(P.ASK_SYS, P.ask_user(question, body), task="ask", stream=True)


# ---------------- 阶段综述 ----------------

def _mech_summary(rows) -> str:
    """无可用模型时的机械摘要：每章一行，保留因果主干。"""
    return "\n".join(f"第{r['no']}章《{r['title']}》：{truncate(r['summary'], 130)}" for r in rows)


def rollup_summaries(db: DB, pid: int, no: int, llm, cfg: dict) -> None:
    wcfg = cfg.get("writing", {})
    arc_size = int(wcfg.get("arc_size", 10) or 10)
    every = int(wcfg.get("global_every", 5) or 5)
    arc_no = (no - 1) // arc_size + 1
    key = f"arc-{arc_no}"
    sum_cols = {r["name"] for r in db.q("PRAGMA table_info(summary)")}
    has_stale = "stale" in sum_cols
    rows = db.q("""SELECT no,title,summary FROM chapter WHERE project_id=? AND no>=? AND no<=? AND summary<>''
                   ORDER BY no""", (pid, (arc_no - 1) * arc_size + 1, arc_no * arc_size))
    if rows:
        prev = db.one("SELECT * FROM summary WHERE project_id=? AND level='arc' AND key=?", (pid, key))
        prev_content = "" if (prev and has_stale and prev["stale"]) else (prev["content"] if prev else "")
        if llm is None:
            content = _mech_summary(rows)
        else:
            body = "\n\n".join(f"第{r['no']}章《{r['title']}》\n{r['summary']}" for r in rows)
            try:
                content = llm.text(P.SUMMARY_SYS, P.summary_user(prev_content, body),
                                   task="summary", stream=False)
            except Exception:
                content = _mech_summary(rows)
        if has_stale:
            db.ex("""INSERT INTO summary(project_id,level,key,content,covers_from,covers_to,stale,updated_at)
                     VALUES(?,'arc',?,?,?,?,0,?)
                     ON CONFLICT(project_id,level,key) DO UPDATE SET content=excluded.content,
                     covers_from=excluded.covers_from, covers_to=excluded.covers_to, stale=0,
                     updated_at=excluded.updated_at""",
                  (pid, key, truncate(content, 4000), rows[0]["no"], rows[-1]["no"], now()))
        else:
            db.ex("""INSERT INTO summary(project_id,level,key,content,covers_from,covers_to,updated_at)
                     VALUES(?,'arc',?,?,?,?,?)
                     ON CONFLICT(project_id,level,key) DO UPDATE SET content=excluded.content,
                     covers_to=excluded.covers_to, updated_at=excluded.updated_at""",
                  (pid, key, truncate(content, 4000), rows[0]["no"], rows[-1]["no"], now()))

    if no % every == 0:
        rows = db.q("""SELECT no,title,summary FROM chapter WHERE project_id=? AND no<=? AND no>? AND summary<>''
                       ORDER BY no""", (pid, no, max(0, no - every)))
        if rows:
            prev = db.one("SELECT * FROM summary WHERE project_id=? AND level='global' AND key='main'", (pid,))
            prev_content = "" if (prev and has_stale and prev["stale"]) else (prev["content"] if prev else "")
            if llm is None:
                all_rows = db.q("""SELECT no,title,summary FROM chapter
                                   WHERE project_id=? AND no<=? AND summary<>'' ORDER BY no""", (pid, no))
                content = _mech_summary(all_rows[-30:])
            else:
                body = "\n\n".join(f"第{r['no']}章：{r['summary']}" for r in rows)
                try:
                    content = llm.text(P.SUMMARY_SYS, P.summary_user(prev_content, body),
                                       task="summary", stream=False)
                except Exception:
                    content = _mech_summary(rows)
            if has_stale:
                db.ex("""INSERT INTO summary(project_id,level,key,content,covers_from,covers_to,stale,updated_at)
                         VALUES(?,'global','main',?,1,?,0,?)
                         ON CONFLICT(project_id,level,key) DO UPDATE SET content=excluded.content,
                         covers_to=excluded.covers_to, stale=0, updated_at=excluded.updated_at""",
                      (pid, truncate(content, 4000), no, now()))
            else:
                db.ex("""INSERT INTO summary(project_id,level,key,content,covers_from,covers_to,updated_at)
                         VALUES(?,'global','main',?,1,?,?)
                         ON CONFLICT(project_id,level,key) DO UPDATE SET content=excluded.content,
                         covers_to=excluded.covers_to, updated_at=excluded.updated_at""",
                      (pid, truncate(content, 4000), no, now()))
    db.commit()
