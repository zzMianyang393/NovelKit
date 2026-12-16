"""上下文装配：每章开写前，把长期记忆压缩成一份可控预算的“写作包”。"""
from __future__ import annotations

import json
import re

from pathlib import Path

from .db import DB
from .knowledge import open_foreshadows
from .memory import character_state_at, render_hits, search
from .prompts import render_tone
from .textutil import truncate


def _load_persona_bible(slug: str) -> dict:
    p = Path("设定") / (slug or "") / "05_人物言行圣经.json"
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data.get("characters") or {}
    except Exception:
        return {}

SECTION_ORDER = ["book", "outline", "recap", "characters", "world", "timeline", "foreshadow", "history"]
# 预算不足时，从后往前砍
DROP_ORDER = ["history", "world", "timeline", "characters", "recap"]


def _outline_of(ch) -> dict:
    return DB.jloads(ch["outline"], {}) if ch else {}


def render_outline(o: dict) -> str:
    if not o:
        return "（本章暂无大纲，请依据前文自行推进，并保持钩子）"
    lines = []
    if o.get("title"):
        lines.append(f"标题：{o['title']}")
    for k, label in (("goal", "本章目标"), ("conflict", "核心冲突"), ("turn", "反转"),
                     ("scenes", "场景节拍"), ("hook", "章末钩子"), ("threads", "涉及线索"),
                     ("foreshadow_plant", "需埋设伏笔"), ("foreshadow_payoff", "需推进/回收伏笔")):
        v = o.get(k)
        if isinstance(v, list):
            if k == "scenes":
                lines.append(f"{label}：")
                for i, x in enumerate(v, 1):
                    if isinstance(x, dict):
                        bits = [f"[{x['loc']}]" if x.get("loc") else "", x.get("goal") or "",
                                f"冲突：{x['conflict']}" if x.get("conflict") else "",
                                f"转折：{x['turn']}" if x.get("turn") else "",
                                f"情绪：{x['emotion']}" if x.get("emotion") else "",
                                f"钩子：{x['hook']}" if x.get("hook") else ""]
                        lines.append(f"  {i}) " + "｜".join(b for b in bits if b))
                    elif x:
                        lines.append(f"  {i}) {x}")
                continue
            v = "；".join(str(x) for x in v if x)
        if v:
            lines.append(f"{label}：{v}")
    if o.get("characters"):
        lines.append(f"出场人物：{'、'.join(o['characters'])}")
    if o.get("tension") or o.get("beat_type"):
        lines.append(f"节奏定位：张力 {o.get('tension', '-')}/10" + (f"｜{o['beat_type']}" if o.get("beat_type") else ""))
    if o.get("notes"):
        lines.append(f"补充：{o['notes']}")
    return "\n".join(lines) or "（空大纲）"


def _profile(db: DB, pid: int, row, no: int, persona_map: dict | None = None) -> str:
    # 公开档案只保留初见信息，毒医等中期揭晓用独立阶段更新；
    # 血脉等最终秘密继续受 secret_from 约束，不混入 background。
    public = dict(row)
    disclosures = DB.jloads(public.get("disclosures") or "[]", [])
    if isinstance(disclosures, list):
        for disclosure in sorted(
                (item for item in disclosures if isinstance(item, dict)
                 and isinstance(item.get("from_chapter"), int)),
                key=lambda item: item["from_chapter"]):
            if disclosure["from_chapter"] <= no:
                for key in ("appearance", "personality", "speech", "background", "goal", "notes"):
                    if disclosure.get(key):
                        public[key] = disclosure[key]
    row = public
    st = character_state_at(db, row["id"], no - 1)
    is_gone_yet = (row["status"] in ("dead", "sealed")) and (0 < (row["last_chapter"] or 0) < no)
    hist_status = row["status"] if is_gone_yet else "active"
    parts = [f"- {row['name']}｜{row['role'] or '人物'}｜{hist_status}"]
    if row["aliases"]:
        parts.append(f"  别名：{row['aliases']}")
    for k, label, lim in (("appearance", "外貌", 60), ("personality", "性格", 70),
                          ("speech", "说话方式", 50), ("background", "来历", 110),
                          ("goal", "目标", 70)):
        if row[k]:
            parts.append(f"  {label}：{truncate(row[k], lim)}")
    pm = (persona_map or {}).get(row["name"])
    if isinstance(pm, dict):
        if pm.get("thinking_model"):
            parts.append(f"  固定思考方式：{truncate(pm['thinking_model'], 110)}")
        if pm.get("action_style"):
            parts.append(f"  固定做事方式：{truncate(pm['action_style'], 130)}")
        if pm.get("micro_habits"):
            parts.append(f"  可按情境选用的动作：{truncate(pm['micro_habits'], 80)}（无需逐章出现，已有近似场景时改写选择或反应）")
        cps = pm.get("catchphrases") or []
        if pm.get("speech_style") or cps:
            cp_txt = " / ".join(cps[:4])
            parts.append(
                f"  固定腔调与口头禅：{truncate(pm.get('speech_style', ''), 60)}"
                + (f"（代表口癖：{cp_txt}；自然点缀，单章勿超2次）" if cp_txt else "")
            )
    # 秘密按披露章号放行，避免提前剧透污染写作模型
    keys = row.keys()
    gate = (row["secret_from"] if "secret_from" in keys else 0) or 0
    if row["secret"] and no >= gate:
        parts.append(f"  秘密（不可直接写出）：{truncate(row['secret'], 90)}")
    if st:
        cur = []
        for k, label in (("location", "所在"), ("condition", "状态"), ("goal", "当下目标"), ("knowledge", "已知")):
            if st[k]:
                cur.append(f"{label}：{truncate(st[k], 50)}")
        if cur:
            tag = "初始设定" if st["chapter_no"] == 0 else f"第{st['chapter_no']}章末"
            parts.append(f"  {tag}：" + "；".join(cur))
    rels = db.q("""SELECT r.*, a.name AS an, b.name AS bn,
                          a.first_chapter AS afc, b.first_chapter AS bfc
                   FROM relation r
                   JOIN character a ON a.id=r.a_id JOIN character b ON b.id=r.b_id
                   WHERE r.project_id=? AND (r.a_id=? OR r.b_id=?)
                   ORDER BY r.strength DESC LIMIT 8""",
                (pid, row["id"], row["id"]))
    if rels:
        grouped: dict[str, list[str]] = {}
        for r in rels:
            other = r["bn"] if r["a_id"] == row["id"] else r["an"]
            # 对方还没登场的关系不能提前喂给写作模型，否则会写出还没见过的人
            other_fc = r["bfc"] if r["a_id"] == row["id"] else r["afc"]
            if not other_fc or other_fc > no:
                continue
            tag = f"{r['kind']}" + (f"/{r['strength']}" if r["strength"] else "")
            grouped.setdefault(other, []).append(tag)
        if grouped:
            parts.append("  关系：" + "、".join(f"{k}（{'；'.join(v)}）" for k, v in grouped.items()))
    if row["notes"]:
        parts.append(f"  备注：{truncate(row['notes'], 80)}")
    return "\n".join(parts)


def build_context(db: DB, pid: int, no: int, cfg: dict, project=None) -> dict:
    project = project or db.one("SELECT * FROM project WHERE id=?", (pid,))
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    o = _outline_of(ch)
    wcfg = cfg.get("writing", {})
    budget = int(wcfg.get("context_chars", 16000))
    recent_n = int(wcfg.get("recent_summaries", 6))
    k = int(wcfg.get("retrieve_k", 6))

    sec: dict[str, str] = {}

    # 1 本书
    book = [f"《{project['title']}》", f"类型：{project['genre'] or '未定'}",
            f"核心设定：{truncate(project['premise'] or '', 500)}",
            f"叙事风格：{project['style'] or '冷峻克制'}"]
    plan = db.one("SELECT content FROM summary WHERE project_id=? AND level='plan' AND key='main'", (pid,))
    if plan and plan["content"]:
        book.append(f"整体构思：{truncate(plan['content'], 600)}")
    # 当前卷的位置感：长篇连载最容易在这里跑偏
    vol = None
    if ch and ch["volume_no"]:
        vol = db.one("SELECT * FROM volume WHERE project_id=? AND no=?", (pid, ch["volume_no"]))
    if vol:
        book.append(f"本卷：第{vol['no']}卷《{vol['title']}》"
                    + (f"（第{vol['from_ch']}-{vol['to_ch']}章）" if vol["from_ch"] else ""))
        if vol["theme"]:
            book.append(f"卷主题：{truncate(vol['theme'], 160)}")
        if vol["synopsis"]:
            book.append(f"卷走向：{truncate(vol['synopsis'], 260)}")
    sp_path = Path("设定") / (project["slug"] if project and "slug" in project.keys() else "") / "style_profile.json"
    if sp_path.exists():
        try:
            sp = json.loads(sp_path.read_text(encoding="utf-8"))
            if sp.get("guidelines"):
                book.append("文风样本约束：" + "；".join(sp["guidelines"][:4]))
        except Exception:
            pass
    sec["book"] = "\n".join(book)

    # 2 大纲
    outline_txt = f"第{no}章\n" + render_outline(o)
    q_idea = " ".join(str(o.get(k, "")) for k in ("title", "goal", "conflict", "turn", "threads"))
    if q_idea.strip():
        idea_hits = search(db, pid, q_idea, kinds=["idea"], k=3)
        if idea_hits:
            outline_txt += "\n相关待用灵感：" + "；".join(f"{h['label']}({truncate(h['text'], 50)})" for h in idea_hits)
    sec["outline"] = outline_txt

    # 3 前情提要（跳过已被标记过期的摘要，避免旧版事实混入写作包）
    sum_cols = {r["name"] for r in db.q("PRAGMA table_info(summary)")}
    stale_sql = " AND COALESCE(stale, 0)=0" if "stale" in sum_cols else ""
    g = db.one(
        f"SELECT content FROM summary WHERE project_id=? AND level='global' AND key='main' "
        f"AND covers_to BETWEEN 1 AND ?{stale_sql}",
        (pid, no - 1),
    )
    recap = []
    if g and g["content"]:
        recap.append("【全书前情】" + g["content"])
    rows = db.q("""SELECT no,title,summary FROM chapter WHERE project_id=? AND no<? AND summary<>''
                   ORDER BY no DESC LIMIT ?""", (pid, no, recent_n))
    if rows:
        recap.append("【最近章节】")
        for r in reversed(rows):
            recap.append(f"第{r['no']}章《{r['title']}》：{truncate(r['summary'], 240)}")
    sec["recap"] = "\n".join(recap)

    # 4 人物：大纲点名 + 最近出场 + 高重要度
    names: list[str] = []
    for n in (o.get("characters") or []):
        if isinstance(n, str) and n.strip():
            names.append(n.strip())
    # 开篇只给大纲点名的人；有前文后才补“最近出场 / 高重要度”，避免第一章就把后期角色拉进来
    if no > 1:
        for r in db.q("""SELECT DISTINCT c.name FROM character c JOIN character_state s ON s.character_id=c.id
                         WHERE c.project_id=? AND s.chapter_no>=? AND s.chapter_no<? AND s.chapter_no>0
                         AND (c.first_chapter<=? OR c.first_chapter=0)
                         ORDER BY c.importance DESC LIMIT 6""",
                      (pid, max(0, no - 3), no, no)):
            if r["name"] not in names:
                names.append(r["name"])
        for r in db.q("""SELECT DISTINCT c.name FROM character c JOIN character_state s ON s.character_id=c.id
                         WHERE c.project_id=? AND s.chapter_no<? AND (c.first_chapter<=? OR c.first_chapter=0)
                         ORDER BY c.importance DESC, s.chapter_no DESC LIMIT 4""", (pid, no, no)):
            if r["name"] not in names:
                names.append(r["name"])
    persona_map = _load_persona_bible(project["slug"] if project and "slug" in project.keys() else "")
    prof_lines = []
    seen_ids = set()
    for nm in names[:10]:
        row = db.one("SELECT * FROM character WHERE project_id=? AND name=?", (pid, nm))
        if not row:
            for cand in db.q("SELECT * FROM character WHERE project_id=?", (pid,)):
                if nm and (nm in (cand["name"] or "") or cand["name"] in nm):
                    row = cand
                    break
        if not row or row["id"] in seen_ids:
            continue
        seen_ids.add(row["id"])
        prof_lines.append(_profile(db, pid, row, no, persona_map))
    # 已在本章之前死亡/退场的人提醒，避免写活（严格按 last_chapter < no 判定，防止重写前文时剧透后文死亡）
    gone_rows = db.q(
        "SELECT name, status FROM character WHERE project_id=? AND status IN ('dead','sealed') AND last_chapter>0 AND last_chapter<?",
        (pid, no),
    )
    if gone_rows:
        prof_lines.append("离开/不可出场：" + "、".join(f"{r['name']}（{r['status']}）" for r in gone_rows))
    sec["characters"] = "\n".join(prof_lines)

    # 5 世界观：按本章大纲检索
    qtext = " ".join(str(o.get(k, "")) for k in ("goal", "conflict", "turn", "threads"))
    qtext += " " + " ".join(names[:4])
    hits_world = search(db, pid, qtext, kinds=["world"], k=5, before_chapter=no)
    world = []
    for h in hits_world:
        name = h["label"].split("·", 1)[-1]
        body = h["text"].split("\n")[0]
        # 检索块正文以「名称（category）」开头，与行首的名字重复，剥掉省预算
        body = re.sub(rf"^{re.escape(name)}（[a-z]+）\s*", "", body) or body
        world.append(f"- {name}：{truncate(body, 150)}")
    # 核心条目兜底（严格限定 first_chapter < no，避免后文才出场的新设定/道具剧透到前章）
    core = db.q(
        "SELECT * FROM world_entry WHERE project_id=? AND importance>=4 "
        "AND (first_chapter=0 OR first_chapter<?) "
        "ORDER BY importance DESC, first_chapter ASC, id ASC LIMIT 4",
        (pid, no),
    )
    labels = {w.split('：')[0].lstrip('- ') for w in world}
    for c in core:
        if c["name"] not in labels:
            world.append(f"- {c['name']}：{truncate(c['detail'], 140)}")
    sec["world"] = "\n".join(world)

    # 6 时间线
    evs = db.q("SELECT * FROM timeline_event WHERE project_id=? AND chapter_no<? ORDER BY chapter_no DESC, seq DESC LIMIT 8",
               (pid, no))
    tl = []
    for e in reversed(evs):
        t = f"- 第{e['chapter_no']}章"
        if e["story_time"]:
            t += f"·{e['story_time']}"
        t += f"：{e['title']}"
        if e["detail"]:
            t += f" —— {truncate(e['detail'], 90)}"
        tl.append(t)
    sec["timeline"] = "\n".join(tl)

    # 7 伏笔
    fs_rows = open_foreshadows(db, pid, before_chapter=no)
    forced = set()
    for x in (o.get("foreshadow_payoff") or []):
        forced.add(str(x).strip())
    fs_lines = []
    for f in fs_rows[:12]:
        clues = DB.jloads(f["clues"], [])
        last = clues[-1] if clues else None
        where = f"第{f['planted_chapter']}章埋" if f["planted_chapter"] else "预定埋设"
        line = f"- {f['code']}《{f['title']}》[{f['status']}｜{where}｜重要度{f['importance']}]"
        if f["detail"]:
            line += f"\n  埋设：{truncate(f['detail'], 100)}"
        if last and not (f["detail"] and str(last.get("text") or "")[:16] == f["detail"][:16]):
            line += f"\n  最近线索（第{last.get('ch')}章）：{truncate(str(last.get('text')), 90)}"
        if forced and (f["code"] in forced or f["title"] in forced or any(f["title"] and f["title"] in x for x in forced)):
            line += "\n  ★ 本章必须推进或回收"
        if f["planned_payoff"]:
            line += f"\n  计划第{f['planned_payoff']}章回收"
        fs_lines.append(line)
    overdue = [f for f in fs_rows if f["planned_payoff"] and f["planned_payoff"] <= no]
    if overdue:
        fs_lines.append("⚠ 已到计划回收期仍未收：" + "、".join(f"{f['code']}{f['title']}" for f in overdue[:5]))
    sec["foreshadow"] = "\n".join(fs_lines)

    # 8 历史片段
    hits = search(db, pid, qtext, kinds=["chapter", "summary"], k=k + 3, before_chapter=max(1, no - 1),
                  exclude_labels=[f"第{no}章 {ch['title']}" if ch else ""])
    # 同一章同时命中摘要与正文时只保留信息量更大的正文，避免重复占预算
    ch_hit = {h["chapter_no"] for h in hits if h["kind"] == "chapter"}
    hits = [h for h in hits if not (h["kind"] == "summary" and h["chapter_no"] in ch_hit)]
    sec["history"] = render_hits(hits[:k], 300)

    # 预算裁剪
    sec = _fit(sec, budget)

    return {
        "sections": sec,
        "chars": sum(len(v) for v in sec.values()),
        "words": int(project["target_words"] or wcfg.get("target_words") or 3000),
        "style": project["style"] or "冷峻克制，画面感强，对白有潜台词",
        "pov": project["pov"] or "第三人称限知",
        "tone_block": render_tone(DB.jloads(project["tone"] if "tone" in project.keys() else "", {})),
        "outline": o,
        "outline_text": render_outline(o),
        "no": no,
        "title": project["title"],
    }


def _fit(sec: dict[str, str], budget: int) -> dict[str, str]:
    sec = dict(sec)
    total = sum(len(v) for v in sec.values())
    if total <= budget:
        return sec
    excess = total - budget
    for key in DROP_ORDER:
        if excess <= 0:
            break
        body = sec.get(key) or ""
        if not body:
            continue
        keep = max(0, len(body) - excess - 40)
        if keep < 200:
            sec[key] = ""          # 整段砍掉，别留半句
        else:
            sec[key] = truncate(body, keep)
        excess = sum(len(v) for v in sec.values()) - budget
    return sec


def critic_context(db: DB, pid: int, no: int, ctx: dict) -> str:
    """给审稿人一份紧凑的事实清单。"""
    parts = []
    for key in ("outline", "recap", "characters", "foreshadow", "timeline"):
        body = (ctx.get("sections") or {}).get(key)
        if body:
            label = {"outline": "本章大纲", "recap": "前情", "characters": "人物档案",
                     "foreshadow": "伏笔", "timeline": "时间线"}[key]
            parts.append(f"【{label}】\n{truncate(body, 2200)}")
    return "\n\n".join(parts)
