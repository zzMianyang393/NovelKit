"""长篇防崩工具：前情提要（recap）、伏笔健康度、数值台账（ledger）。

全部基于已有记忆表，只读展示；数值台账写入 `metric` 表（迁移 v2）。
"""
from __future__ import annotations

import re
from typing import Any

from .db import DB, now
from .textutil import truncate

_NUM = re.compile(r"-?\d+(?:\.\d+)?")


# ---------------- 数值台账 ----------------

def parse_value(v: Any, rank_scale: tuple[str, ...] | list[str] = ()) -> float | None:
    """把 '第七层'、'1200', 3.5 之类解析成数字；解析不出返回 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or "").strip()
    if rank_scale:
        for idx, rk in enumerate(rank_scale, 1):
            if rk and (s == rk or rk in s):
                return float(idx)
    m = _NUM.search(s)
    if m:
        return float(m.group())
    # 中文数字（一到九十九）
    digits = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    cn = re.search(r"[零一二两三四五六七八九十]+", s)
    if not cn:
        return None
    t = cn.group()
    if "十" in t:
        a, _, b = t.partition("十")
        tens = digits.get(a, 1) if a else 1
        ones = digits.get(b, 0) if b else 0
        return float(tens * 10 + ones)
    if len(t) == 1:
        return float(digits[t])
    return None


def record_metrics(db: DB, pid: int, items: Any, no: int, rules: dict[str, dict] | None = None, rank_scale: tuple[str, ...] | list[str] = ()) -> dict:
    """写入本章数值，并按 rules.json 的 metric_rules 检查倒退/跳变。返回 {"metrics": n, "flags": m}。"""
    out = {"metrics": 0, "flags": 0}
    if not isinstance(items, list):
        return out
    rules = rules or {}
    for it in items:
        if not isinstance(it, dict):
            continue
        subject = str(it.get("subject") or "").strip()[:40]
        name = str(it.get("name") or "").strip()[:40]
        val = parse_value(it.get("value"), rank_scale=rank_scale)
        if not subject or not name or val is None:
            continue
        unit = str(it.get("unit") or "").strip()[:12]
        note = str(it.get("note") or "").strip()[:200]
        db.ex("""INSERT INTO metric(project_id,subject,name,chapter_no,value,unit,note,created_at)
                 VALUES(?,?,?,?,?,?,?,?)
                 ON CONFLICT(project_id,subject,name,chapter_no)
                 DO UPDATE SET value=excluded.value, unit=excluded.unit, note=excluded.note""",
              (pid, subject, name, no, val, unit, note, now()))
        out["metrics"] += 1
        out["flags"] += _check_metric(db, pid, subject, name, no, val, unit, rules.get(name) or {})
    return out


def _check_metric(db: DB, pid: int, subject: str, name: str, no: int, val: float, unit: str, rule: dict) -> int:
    prev = db.one("""SELECT chapter_no, value FROM metric WHERE project_id=? AND subject=? AND name=?
                     AND chapter_no<? ORDER BY chapter_no DESC LIMIT 1""", (pid, subject, name, no))
    if not prev:
        return 0
    problems = []
    if rule.get("monotonic") and val < prev["value"]:
        problems.append(f"{subject}的「{name}」从第{prev['chapter_no']}章的 {prev['value']:g}{unit} "
                        f"倒退到第{no}章的 {val:g}{unit}（本书规定该数值只增不减）")
    step = rule.get("max_step")
    if step and abs(val - prev["value"]) > float(step):
        problems.append(f"{subject}的「{name}」从第{prev['chapter_no']}章的 {prev['value']:g}{unit} "
                        f"跳到第{no}章的 {val:g}{unit}，单次变化超过上限 {step}")
    n = 0
    for msg in problems:
        if db.one("SELECT id FROM flag WHERE project_id=? AND chapter_no=? AND message=?", (pid, no, msg)):
            continue
        db.ex("""INSERT INTO flag(project_id,chapter_no,severity,kind,message,evidence,fix,resolved,created_at)
                 VALUES(?,?,?,?,?,?,?,0,?)""",
              (pid, no, "mid", "数值", msg, "", "核对正文与前文数值，必要时补写变化原因或修正数值", now()))
        n += 1
    return n


def revert_metrics(db: DB, pid: int, no: int) -> int:
    n = len(db.q("SELECT id FROM metric WHERE project_id=? AND chapter_no=?", (pid, no)))
    db.ex("DELETE FROM metric WHERE project_id=? AND chapter_no=?", (pid, no))
    return n


def ledger(db: DB, pid: int, subject: str = "", name: str = "") -> str:
    sql = "SELECT * FROM metric WHERE project_id=?"
    args: list = [pid]
    if subject:
        sql += " AND subject=?"
        args.append(subject)
    if name:
        sql += " AND name=?"
        args.append(name)
    rows = db.q(sql + " ORDER BY subject, name, chapter_no", args)
    if not rows:
        return "数值台账还是空的。抽取结果里的 metrics 字段会自动入账（境界、金钱、年龄等）。"
    series: dict[tuple[str, str], list] = {}
    for r in rows:
        series.setdefault((r["subject"], r["name"]), []).append(r)
    out = []
    for (subj, nm), rs in series.items():
        unit = rs[-1]["unit"] or ""
        trail = " → ".join(f"第{r['chapter_no']}章 {r['value']:g}{unit}" for r in rs[-8:])
        out.append(f"{subj}·{nm}：{trail}")
    return "\n".join(out)


# ---------------- 伏笔健康度 ----------------

def foreshadow_health(db: DB, pid: int, at: int, dormant_after: int = 20) -> dict[str, list]:
    """返回 overdue（到期未收）与 dormant（久未提及）两组未回收伏笔。"""
    rows = db.q("SELECT * FROM foreshadow WHERE project_id=? AND status IN ('open','reinforced') "
                "AND planted_chapter<=? ORDER BY importance DESC, planted_chapter", (pid, at))
    overdue, dormant = [], []
    for f in rows:
        if f["planned_payoff"] and f["planned_payoff"] <= at:
            overdue.append(f)
        clues = DB.jloads(f["clues"], [])
        last = max([int(c.get("ch") or 0) for c in clues if isinstance(c, dict)] + [f["planted_chapter"] or 0])
        if at - last >= dormant_after and f["id"] not in {o["id"] for o in overdue}:
            dormant.append(f)
    return {"overdue": overdue, "dormant": dormant}


def render_health(db: DB, pid: int, at: int, dormant_after: int = 20) -> str:
    h = foreshadow_health(db, pid, at, dormant_after)
    out = []
    if h["overdue"]:
        out.append(f"已到计划回收期（截至第{at}章）仍未收：")
        for f in h["overdue"]:
            out.append(f"  ⚠ {f['code']}《{f['title']}》 计划第{f['planned_payoff']}章，已拖 {at - f['planned_payoff']} 章")
    if h["dormant"]:
        out.append(f"超过 {dormant_after} 章没有任何推进的伏笔：")
        for f in h["dormant"]:
            out.append(f"  ○ {f['code']}《{f['title']}》 第{f['planted_chapter']}章埋")
    if not out:
        out.append("没有超期或长期搁置的伏笔。")
    return "\n".join(out)


# ---------------- 前情提要 ----------------

def recap(db: DB, pid: int, at: int = 0, recent: int = 5, dormant_after: int = 20) -> str:
    """一页纸“现在是什么局面”。at=0 表示截至已写到的最后一章。"""
    p = db.one("SELECT * FROM project WHERE id=?", (pid,))
    last = db.val("SELECT MAX(no) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0) or 0
    at = min(at, last) if at else last
    if not at:
        return "还没有写完的章节，暂无前情可提。"
    out = [f"《{p['title']}》前情提要 · 截至第{at}章", "═" * 56]

    g = db.one("SELECT content FROM summary WHERE project_id=? AND level='global' AND key='main' "
               "AND covers_to BETWEEN 1 AND ?", (pid, at))
    if g and g["content"]:
        out += ["【全书脉络】", truncate(g["content"], 500), ""]

    rows = db.q("SELECT no,title,summary,hook FROM chapter WHERE project_id=? AND no<=? AND summary<>'' "
                "ORDER BY no DESC LIMIT ?", (pid, at, recent))
    if rows:
        out.append(f"【最近 {len(rows)} 章】")
        for r in reversed(rows):
            out.append(f"第{r['no']}章《{r['title']}》：{truncate(r['summary'], 200)}")
        hook = rows[0]["hook"]
        if hook:
            out.append(f"▶ 章末悬念：{hook}")
        out.append("")

    chars = db.q("""SELECT c.id, c.name, c.status, c.importance FROM character c
                    WHERE c.project_id=? AND c.status NOT IN ('dead') AND (c.first_chapter<=? OR c.first_chapter=0)
                    ORDER BY c.importance DESC, c.last_chapter DESC LIMIT 8""", (pid, at))
    lines = []
    for c in chars:
        s = db.one("SELECT * FROM character_state WHERE character_id=? AND chapter_no<=? "
                   "ORDER BY chapter_no DESC LIMIT 1", (c["id"], at))
        if not s:
            continue
        bits = [f"在{s['location']}" if s["location"] else "", s["condition"] or "",
                f"目标：{s['goal']}" if s["goal"] else "", f"所知：{truncate(s['knowledge'], 40)}" if s["knowledge"] else ""]
        lines.append(f"  {c['name']}（第{s['chapter_no']}章）" + "；".join(b for b in bits if b))
    if lines:
        out += ["【人物当前状态】"] + lines + [""]
    gone = db.q("SELECT name,status FROM character WHERE project_id=? AND status IN ('dead','sealed') "
                "AND last_chapter>0 AND last_chapter<=?", (pid, at))
    if gone:
        out += ["已离场（不可再写活）：" + "、".join(f"{r['name']}({r['status']})" for r in gone), ""]

    evs = db.q("SELECT * FROM timeline_event WHERE project_id=? AND chapter_no<=? "
               "ORDER BY chapter_no DESC, seq DESC LIMIT 6", (pid, at))
    if evs:
        out.append("【最近事件】")
        for e in reversed(evs):
            t = f"第{e['chapter_no']}章" + (f"·{e['story_time']}" if e["story_time"] else "")
            out.append(f"  {t}：{e['title']}")
        out.append("")

    open_fs = db.q("SELECT * FROM foreshadow WHERE project_id=? AND status IN ('open','reinforced') "
                   "AND planted_chapter<=? ORDER BY importance DESC LIMIT 8", (pid, at))
    if open_fs:
        out.append("【未回收伏笔（按重要度）】")
        for f in open_fs:
            out.append(f"  {f['code']}《{f['title']}》第{f['planted_chapter']}章埋"
                       + (f"，计划第{f['planned_payoff']}章收" if f["planned_payoff"] else ""))
    out.append(render_health(db, pid, at, dormant_after))
    out.append("")

    latest = db.q("""SELECT m.* FROM metric m JOIN (
                       SELECT subject,name,MAX(chapter_no) mx FROM metric
                       WHERE project_id=? AND chapter_no<=? GROUP BY subject,name) t
                     ON m.subject=t.subject AND m.name=t.name AND m.chapter_no=t.mx
                     WHERE m.project_id=? ORDER BY m.subject, m.name""", (pid, at, pid))
    if latest:
        out.append("【当前数值】")
        for m in latest:
            out.append(f"  {m['subject']}·{m['name']}：{m['value']:g}{m['unit'] or ''}（第{m['chapter_no']}章）")
        out.append("")

    flags = db.q("SELECT * FROM flag WHERE project_id=? AND resolved=0 ORDER BY chapter_no DESC LIMIT 5", (pid,))
    if flags:
        out.append(f"【未处理的一致性问题 {len(flags)} 条（最近）】")
        for f in flags:
            out.append(f"  第{f['chapter_no']}章[{f['kind']}] {truncate(f['message'], 80)}")
        out.append("")

    try:
        notes = db.q("SELECT * FROM note WHERE project_id=? AND status='open' ORDER BY chapter_no ASC, id ASC LIMIT 5", (pid,))
    except Exception:
        notes = []
    if notes:
        out.append(f"【未处理批注 {len(notes)} 条】")
        for n in notes:
            where = f"第{n['chapter_no']}章" if n["chapter_no"] else "全书"
            out.append(f"  #{n['id']} [{where}｜{n['kind']}] {truncate(n['content'], 80)}")
    return "\n".join(out).rstrip()


# ---------------- 完本检查 ----------------

def finish_check(db: DB, pid: int) -> str:
    """全书完本检查：章号连续性、伏笔回收率、核心人物交代、未处理问题与批注。"""
    p = db.one("SELECT * FROM project WHERE id=?", (pid,))
    chs = db.q("SELECT no, title, word_count FROM chapter WHERE project_id=? AND text<>'' ORDER BY no", (pid,))
    if not chs:
        return "还没有已写完的章节。"
    nos = [int(r["no"]) for r in chs]
    last_no = nos[-1]
    total_words = sum(int(r["word_count"] or 0) for r in chs)
    avg_words = total_words // len(chs)
    missing = [n for n in range(1, last_no + 1) if n not in set(nos)]

    out = [f"《{p['title']}》完本检查报告", "═" * 56]
    out.append(f"正文规模：{len(chs)} 章（第 1–{last_no} 章）｜总计 {total_words:,} 字｜均章 {avg_words:,} 字")
    if missing:
        sample = "、".join(str(x) for x in missing[:12]) + ("…" if len(missing) > 12 else "")
        out.append(f"⚠ 缺失/空章（{len(missing)} 章）：第 {sample} 章")
    else:
        out.append("✓ 章号连续，无空章")
    out.append("")

    # 伏笔回收率
    all_fs = db.q("SELECT * FROM foreshadow WHERE project_id=? ORDER BY importance DESC, planted_chapter", (pid,))
    resolved_fs = [f for f in all_fs if f["status"] == "resolved"]
    open_fs = [f for f in all_fs if f["status"] in ("open", "reinforced")]
    if all_fs:
        rate = len(resolved_fs) / len(all_fs) * 100
        out.append(f"【伏笔回收】{len(resolved_fs)}/{len(all_fs)} 已回收（{rate:.0f}%）")
        for f in open_fs:
            out.append(f"  ⚠ 未回收：{f['code']}《{f['title']}》第{f['planted_chapter']}章埋（重要度{f['importance']}）")
    else:
        out.append("【伏笔回收】无伏笔记录")
    out.append("")

    # 核心人物交代
    core = db.q(
        "SELECT id, name, role, status, last_chapter, importance FROM character "
        "WHERE project_id=? AND importance>=3 ORDER BY importance DESC, last_chapter DESC",
        (pid,),
    )
    if core:
        tail_cutoff = max(1, int(last_no * 0.8))
        out.append("【核心人物交代（重要度 ≥ 3）】")
        for c in core:
            lc = int(c["last_chapter"] or 0)
            warn = ""
            if c["status"] == "active" and lc < tail_cutoff:
                warn = f"  ⚠ 终盘未再出场（最后在第{lc}章）" if lc else "  ⚠ 从未正式出场"
            elif c["status"] == "missing":
                warn = "  ⚠ 状态仍为失踪（missing）"
            out.append(f"  {c['name']}（{c['role'] or '未标定位'}｜{c['status']}｜末见第{lc}章）{warn}")
        out.append("")

    # 未处理问题与批注
    flags = db.q("SELECT chapter_no, kind, message FROM flag WHERE project_id=? AND resolved=0 ORDER BY chapter_no", (pid,))
    try:
        notes = db.q("SELECT id, chapter_no, kind, content FROM note WHERE project_id=? AND status='open' ORDER BY chapter_no", (pid,))
    except Exception:
        notes = []
    out.append(f"【遗留项】未处理一致性问题 {len(flags)} 条 ｜ 未处理批注 {len(notes)} 条")
    for f in flags[:8]:
        out.append(f"  ✗ 第{f['chapter_no']}章[{f['kind']}] {truncate(f['message'], 70)}")
    for n in notes[:8]:
        where = f"第{n['chapter_no']}章" if n["chapter_no"] else "全书"
        out.append(f"  ○ #{n['id']}[{where}｜{n['kind']}] {truncate(n['content'], 70)}")
    return "\n".join(out).rstrip()


# ---------------- 更新计划与存稿看板 ----------------

def update_schedule(db: DB, pid: int, *, daily_chapters: float | None = None,
                    target_chapters: int | None = None, published: int | None = None) -> dict:
    p = db.one("SELECT meta FROM project WHERE id=?", (pid,))
    meta = DB.jloads(p["meta"] if p else "{}", {})
    sched = dict(meta.get("schedule") or {})
    if daily_chapters is not None:
        if daily_chapters <= 0:
            raise ValueError("日更章数必须大于 0")
        sched["daily_chapters"] = float(daily_chapters)
    if target_chapters is not None:
        if target_chapters < 0:
            raise ValueError("目标总章数不能为负")
        sched["target_chapters"] = int(target_chapters)
    if published is not None:
        if published < 0:
            raise ValueError("已发布章号不能为负")
        sched["published_chapter"] = int(published)
    meta["schedule"] = sched
    db.ex("UPDATE project SET meta=?, updated_at=? WHERE id=?", (DB.jdumps(meta), now(), pid))
    db.commit()
    return sched


def render_schedule(db: DB, pid: int, cfg: dict) -> str:
    p = db.one("SELECT title, meta FROM project WHERE id=?", (pid,))
    meta = DB.jloads(p["meta"] if p else "{}", {})
    sched = dict(meta.get("schedule") or {})
    pf = cfg.get("platform", {})
    daily = float(sched.get("daily_chapters") or pf.get("chapters_per_day") or 2)
    target = int(sched.get("target_chapters") or 0)
    published = int(sched.get("published_chapter") or 0)

    written = int(db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0) or 0)
    last_no = int(db.val("SELECT MAX(no) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0) or 0)
    total_words = int(db.val("SELECT SUM(word_count) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0) or 0)
    buf = max(0, last_no - published)
    days = buf / daily if daily > 0 else 0.0

    out = [f"《{p['title']}》更新与存稿看板", "─" * 44]
    out.append(f"  已写完    {written} 章（至第{last_no}章，累计 {total_words:,} 字）")
    out.append(f"  已发布    第 {published} 章")
    out.append(f"  日更节奏  {daily:g} 章/天")
    warn = "  ⚠ 断更预警：存稿不足 3 天！" if days < 3 else ("  （存稿偏紧）" if days < 7 else "  ✓ 存稿充裕")
    out.append(f"  当前存稿  {buf} 章（可撑 {days:.1f} 天）{warn}")
    if target:
        rem = max(0, target - written)
        pct = min(100.0, written / target * 100)
        out.append(f"  完本目标  {written}/{target} 章（{pct:.1f}%，还差 {rem} 章，按日更约 {rem / daily:.0f} 天）")
    return "\n".join(out)
