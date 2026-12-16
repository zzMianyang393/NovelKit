"""终端报表与导出（不依赖任何网页）。"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .config import path_of
from .db import DB
from .textutil import truncate

BAR_W = 24


def _w(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _pad(s: str, width: int) -> str:
    return s + " " * max(0, width - _w(s))


def _cut(s: str, max_w: int) -> str:
    """按显示宽度截断（中文算 2 格）。"""
    out, w = [], 0
    for c in s or "":
        cw = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if w + cw > max_w:
            return "".join(out) + "…"
        out.append(c)
        w += cw
    return "".join(out)


def _pct_bar(pct: float) -> str:
    filled = int(BAR_W * max(0.0, min(1.0, pct)))
    return "█" * filled + "░" * (BAR_W - filled)


def status(db: DB, pid: int) -> str:
    p = db.one("SELECT * FROM project WHERE id=?", (pid,))
    if not p:
        return "项目不存在"
    total_ch = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=?", (pid,), 0)
    done_ch = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0)
    words = db.val("SELECT SUM(word_count) FROM chapter WHERE project_id=?", (pid,), 0) or 0
    chars = db.val("SELECT COUNT(*) FROM character WHERE project_id=?", (pid,), 0)
    world = db.val("SELECT COUNT(*) FROM world_entry WHERE project_id=?", (pid,), 0)
    events = db.val("SELECT COUNT(*) FROM timeline_event WHERE project_id=?", (pid,), 0)
    fs_open = db.val("SELECT COUNT(*) FROM foreshadow WHERE project_id=? AND status IN ('open','reinforced')", (pid,), 0)
    fs_done = db.val("SELECT COUNT(*) FROM foreshadow WHERE project_id=? AND status='resolved'", (pid,), 0)
    flags = db.val("SELECT COUNT(*) FROM flag WHERE project_id=? AND resolved=0", (pid,), 0)
    fs_total = (fs_open or 0) + (fs_done or 0)
    pct = fs_done / fs_total if fs_total else 0
    nxt = db.val("SELECT MIN(no) FROM chapter WHERE project_id=? AND text=''", (pid,), None)

    lines = []
    inner = 60
    lines.append("╭" + "─" * inner + "╮")
    lines.append("│" + _pad(_cut(f" 《{p['title']}》  {p['genre'] or '未分类'}", inner - 1), inner) + "│")
    lines.append("│" + _pad(_cut(f" 项目：{p['slug']}   风格：{p['style'] or '未设置'}", inner - 1), inner) + "│")
    lines.append("╰" + "─" * inner + "╯")
    lines.append(f"  进度      {done_ch}/{total_ch if total_ch else '?'} 章   {words:,} 字"
                 + (f"   下一步：第{nxt}章" if nxt else "   大纲已写完"))
    lines.append(f"  人物档案  {chars} 人")
    lines.append(f"  世界观    {world} 条")
    lines.append(f"  时间线    {events} 个事件")
    lines.append(f"  伏笔      {fs_done}/{fs_total} 已回收   {_pct_bar(pct)} {pct * 100:.0f}%")
    if flags:
        lines.append(f"  ⚠ 未处理问题 {flags} 个（python novel.py flags）")
    from .knowledge import pending_extract_chapters
    pending = pending_extract_chapters(db, pid)
    if pending:
        p_str = "、".join(f"第{x}章" for x in pending[:8]) + (" 等" if len(pending) > 8 else "")
        lines.append(f"  ⚠ 待抽取章节 {len(pending)} 个：{p_str}（python novel.py learn --chapter {pending[0]}）")
    sum_cols = {r["name"] for r in db.q("PRAGMA table_info(summary)")}
    if "stale" in sum_cols:
        stale_cnt = db.val("SELECT COUNT(*) FROM summary WHERE project_id=? AND COALESCE(stale,0)=1", (pid,), 0) or 0
        if stale_cnt:
            lines.append(f"  ⚠ 过期摘要 {stale_cnt} 条（python novel.py rebuild --from-chapter 1 重建）")

    last = db.q("""SELECT no,title,summary FROM chapter WHERE project_id=? AND text<>''
                   ORDER BY no DESC LIMIT 3""", (pid,))
    if last:
        lines.append("\n  最近章节")
        for r in last:
            lines.append(f"   第{r['no']}章《{r['title']}》  {truncate(r['summary'] or '', 40)}")
    upcoming = db.q("""SELECT no,title,outline FROM chapter WHERE project_id=? AND text='' ORDER BY no LIMIT 3""", (pid,))
    if upcoming:
        lines.append("\n  待写大纲")
        for r in upcoming:
            o = DB.jloads(r["outline"], {})
            lines.append(f"   第{r['no']}章《{r['title']}》  {truncate(o.get('goal', ''), 40)}")
    return "\n".join(lines)


def characters(db: DB, pid: int, name: str = "", limit: int = 30) -> str:
    if name:
        rows = [r for r in db.q("SELECT * FROM character WHERE project_id=?", (pid,))
                if name in r["name"] or name in (r["aliases"] or "")]
        if not rows:
            return f"没有找到人物：{name}"
    else:
        rows = db.q("SELECT * FROM character WHERE project_id=? ORDER BY importance DESC, last_chapter DESC LIMIT ?",
                    (pid, limit))
    if not rows:
        return "还没有人物档案。"
    out = []
    for r in rows:
        out.append("─" * 60)
        out.append(f"【{r['name']}】 {r['role'] or '人物'} ｜ {r['status']} ｜ 重要度 {r['importance']}"
                   f" ｜ 出场 {r['first_chapter']}-{r['last_chapter']}章")
        if r["aliases"]:
            out.append(f"  别名：{r['aliases']}")
        for k, label in (("appearance", "外貌"), ("personality", "性格"), ("speech", "说话方式"),
                         ("background", "来历"), ("goal", "目标"), ("arc", "弧光（仅作者参考）"), ("secret", "秘密"), ("notes", "备注")):
            if r[k]:
                out.append(f"  {label}：{r[k]}")
        sts = db.q("SELECT * FROM character_state WHERE character_id=? ORDER BY chapter_no DESC LIMIT 3", (r["id"],))
        if sts:
            out.append("  最近状态：")
            for s in reversed(sts):
                bits = [f"{k}={s[k]}" for k in ("location", "condition", "goal") if s[k]]
                if bits:
                    out.append(f"    第{s['chapter_no']}章末 " + "；".join(bits))
        rels = db.q("""SELECT r.*, a.name an, b.name bn FROM relation r
                       JOIN character a ON a.id=r.a_id JOIN character b ON b.id=r.b_id
                       WHERE r.project_id=? AND (r.a_id=? OR r.b_id=?) ORDER BY r.strength DESC""",
                    (pid, r["id"], r["id"]))
        if rels:
            out.append("  关系：" + "、".join(
                f"{x['bn'] if x['a_id'] == r['id'] else x['an']}（{x['kind']}）" for x in rels))
    return "\n".join(out)


def timeline(db: DB, pid: int, start: int = 1, end: int = 9999, limit: int = 200) -> str:
    rows = db.q("""SELECT * FROM timeline_event WHERE project_id=? AND chapter_no>=? AND chapter_no<=?
                   ORDER BY chapter_no, seq LIMIT ?""", (pid, start, end, limit))
    if not rows:
        return "时间线还是空的。"
    out = []
    cur = None
    for r in rows:
        if r["chapter_no"] != cur:
            cur = r["chapter_no"]
            out.append(f"\n第{cur}章")
        head = f"  · {r['title']}"
        if r["story_time"]:
            head += f"（{r['story_time']}）"
        out.append(head)
        if r["detail"]:
            out.append(f"    {truncate(r['detail'], 150)}")
        if r["participants"]:
            out.append(f"    参与：{r['participants']}")
    return "\n".join(out).strip()


def foreshadows(db: DB, pid: int, only_open: bool = False) -> str:
    sql = "SELECT * FROM foreshadow WHERE project_id=?"
    if only_open:
        sql += " AND status IN ('open','reinforced')"
    rows = db.q(sql + " ORDER BY status, importance DESC, planted_chapter", (pid,))
    if not rows:
        return "还没有伏笔记录。"
    out = []
    out.append(_pad("编号", 9) + _pad("状态", 13) + _pad("埋设", 8) + _pad("计划", 8) + "标题")
    out.append("─" * 62)
    for r in rows:
        plan = f"第{r['planned_payoff']}章" if r["planned_payoff"] else "-"
        planted = f"第{r['planted_chapter']}章" if r["planted_chapter"] else "未埋"
        out.append(_pad(r["code"], 9) + _pad(r["status"], 13)
                   + _pad(planted, 8) + _pad(plan, 8)
                   + truncate(r["title"], 20))
        if r["detail"]:
            out.append(f"         └ {truncate(r['detail'], 56)}")
        clues = DB.jloads(r["clues"], [])
        if clues:
            detail_head = (r["detail"] or "")[:16]
            for c in clues[-3:]:
                txt = str(c.get("text") or "")
                if detail_head and txt[:16] == detail_head:
                    continue          # 埋设那一章不必重复打印
                out.append(f"         · 第{c.get('ch')}章 {truncate(txt, 50)}")
        if r["payoff_note"]:
            out.append(f"         ✓ 第{r['payoff_chapter']}章回收：{truncate(r['payoff_note'], 50)}")
    return "\n".join(out)


def world(db: DB, pid: int, category: str = "") -> str:
    sql = "SELECT * FROM world_entry WHERE project_id=?"
    args = [pid]
    if category:
        sql += " AND category=?"
        args.append(category)
    rows = db.q(sql + " ORDER BY category, importance DESC", args)
    if not rows:
        return "世界观条目还是空的。"
    out = []
    cat_names = {"location": "地点", "faction": "势力", "item": "物品", "rule": "规则",
                 "concept": "概念", "creature": "生物", "org": "组织"}
    cur = None
    for r in rows:
        if r["category"] != cur:
            cur = r["category"]
            out.append(f"\n【{cat_names.get(cur, cur)}】")
        out.append(f"  · {r['name']}：{truncate(r['detail'], 110)}")
        if r["rules"]:
            out.append(f"    规则：{truncate(r['rules'], 90)}")
    return "\n".join(out).strip()


def summaries(db: DB, pid: int, level: str = "all") -> str:
    rows = db.q("SELECT * FROM summary WHERE project_id=? ORDER BY level, key", (pid,))
    if not rows:
        return "还没有摘要。"
    out = []
    for r in rows:
        if level != "all" and r["level"] != level:
            continue
        out.append(f"── {r['level']} / {r['key']}（覆盖第{r['covers_from']}-{r['covers_to']}章）──")
        out.append(r["content"] or "（空）")
        out.append("")
    return "\n".join(out)


def flags(db: DB, pid: int, all_: bool = False) -> str:
    sql = "SELECT * FROM flag WHERE project_id=?"
    if not all_:
        sql += " AND resolved=0"
    rows = db.q(sql + " ORDER BY chapter_no, severity", (pid,))
    if not rows:
        return "没有待处理问题。"
    out = []
    for r in rows:
        out.append(f"[{r['severity']}] 第{r['chapter_no']}章 · {r['kind']}")
        out.append(f"   {r['message']}")
        if r["evidence"]:
            out.append(f"   依据：{truncate(r['evidence'], 120)}")
        if r["fix"]:
            out.append(f"   建议：{truncate(r['fix'], 120)}")
    return "\n".join(out)


def export_markdown(db: DB, pid: int, cfg: dict, out_path: str = "") -> Path:
    p = db.one("SELECT * FROM project WHERE id=?", (pid,))
    rows = db.q("SELECT * FROM chapter WHERE project_id=? AND text<>'' ORDER BY no", (pid,))
    lines = [f"# {p['title']}", ""]
    if p["premise"]:
        lines += [f"> {p['premise']}", ""]
    lines += ["---", ""]
    for r in rows:
        lines.append(f"## 第{r['no']}章 {r['title']}")
        lines.append("")
        lines.append(r["text"].strip())
        lines.append("")
    # 附录
    lines += ["---", "", "# 附录：设定档案", "", "## 人物"]
    for r in db.q("SELECT * FROM character WHERE project_id=? ORDER BY importance DESC", (pid,)):
        lines.append(f"- **{r['name']}**（{r['role'] or '人物'}，{r['status']}）："
                     f"{truncate(r['personality'] or r['background'] or '', 120)}")
    lines += ["", "## 时间线"]
    for r in db.q("SELECT * FROM timeline_event WHERE project_id=? ORDER BY chapter_no, seq", (pid,)):
        lines.append(f"- 第{r['chapter_no']}章 {r['title']}：{truncate(r['detail'], 100)}")
    lines += ["", "## 伏笔台账"]
    for r in db.q("SELECT * FROM foreshadow WHERE project_id=? ORDER BY code", (pid,)):
        lines.append(f"- {r['code']} {r['title']}（{r['status']}，第{r['planted_chapter']}章埋"
                     + (f"，第{r['payoff_chapter']}章收" if r["payoff_chapter"] else "") + "）")
    if out_path:
        path = Path(out_path)
    else:
        d = path_of(cfg, "exports")
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{p['slug']}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def bible(db: DB, pid: int, cfg: dict | None = None) -> Path:
    """导出一份完整的“设定圣经”，可直接作为续写素材。"""
    p = db.one("SELECT * FROM project WHERE id=?", (pid,))
    lines = [f"# 《{p['title']}》设定圣经", "", f"- 类型：{p['genre']}", f"- 核心设定：{p['premise']}",
             f"- 风格：{p['style']}", ""]
    lines += ["## 人物", ""]
    for r in db.q("SELECT * FROM character WHERE project_id=? ORDER BY importance DESC", (pid,)):
        lines.append(f"### {r['name']}（{r['role']}｜{r['status']}）")
        for k, label in (("aliases", "别名"), ("appearance", "外貌"), ("personality", "性格"),
                         ("speech", "说话方式"), ("background", "来历"), ("goal", "目标"),
                         ("arc", "弧光（仅作者参考）"), ("secret", "秘密"), ("notes", "备注")):
            if r[k]:
                lines.append(f"- {label}：{r[k]}")
        for s in db.q("SELECT * FROM character_state WHERE character_id=? ORDER BY chapter_no", (r["id"],)):
            bits = [f"{k}={s[k]}" for k in ("location", "condition", "goal", "knowledge") if s[k]]
            if bits:
                lines.append(f"- 第{s['chapter_no']}章末：{'；'.join(bits)}")
        lines.append("")
    lines += ["## 世界观", ""]
    for r in db.q("SELECT * FROM world_entry WHERE project_id=? ORDER BY category, importance DESC", (pid,)):
        lines.append(f"- **{r['name']}**（{r['category']}）：{r['detail']}" + (f"　规则：{r['rules']}" if r["rules"] else ""))
    lines += ["", "## 时间线", ""]
    for r in db.q("SELECT * FROM timeline_event WHERE project_id=? ORDER BY chapter_no, seq", (pid,)):
        lines.append(f"- 第{r['chapter_no']}章 {r['story_time'] + ' ' if r['story_time'] else ''}{r['title']}：{r['detail']}")
    lines += ["", "## 伏笔台账", ""]
    for r in db.q("SELECT * FROM foreshadow WHERE project_id=? ORDER BY code", (pid,)):
        lines.append(f"- {r['code']} **{r['title']}** [{r['status']}] 第{r['planted_chapter']}章埋"
                     + (f"，第{r['payoff_chapter']}章回收：{r['payoff_note']}" if r["payoff_chapter"] else ""))
        if r["detail"]:
            lines.append(f"  - {r['detail']}")
    lines += ["", "## 章节摘要", ""]
    for r in db.q("SELECT * FROM chapter WHERE project_id=? AND summary<>'' ORDER BY no", (pid,)):
        lines.append(f"### 第{r['no']}章 {r['title']}")
        lines.append(r["summary"])
        if r["hook"]:
            lines.append(f"- 章末钩子：{r['hook']}")
        lines.append("")
    d = path_of(cfg or {}, "exports")
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{p['slug']}_bible.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------- 平台发布包 ----------------

def _safe(name: str, limit: int = 40) -> str:
    # Windows 禁的是 \ / : * ? " < > |，但中文标点合法。
    # 直接把问号这类换成全角，比替换成空格好看得多（《一剑穿死我？这单得加钱》）。
    s = (name or "").replace("?", "？").replace(":", "：").replace("*", "＊").replace('"', "”")
    s = re.sub(r"[\\/<>\|\r\n\t]+", " ", s).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:limit] or "未命名"


def _vol_dir(no: int, title: str) -> str:
    return f"第{no:02d}卷_{_safe(title, 20)}" if no else "第00卷_未分卷"


def pack(db: DB, pid: int, cfg: dict, with_title: bool = False) -> Path:
    """导出成可直接逐章上传的文件夹。番茄的正文与标题是两个输入框，所以正文 txt 默认只有正文。"""
    p = db.one("SELECT * FROM project WHERE id=?", (pid,))
    root = path_of(cfg, "library") / _safe(f"{p['slug']}_{p['title']}", 60)
    if root.exists():
        # 只清理由本工具生成的子目录，避免误删用户放进来的东西
        for sub in root.iterdir():
            if sub.is_dir() and (sub.name.startswith("第") and "卷_" in sub.name or sub.name == "00_设定"):
                import shutil
                shutil.rmtree(sub, ignore_errors=True)
    (root / "00_设定").mkdir(parents=True, exist_ok=True)

    vols = {r["no"]: r for r in db.q("SELECT * FROM volume WHERE project_id=? ORDER BY no", (pid,))}
    rows = db.q("SELECT * FROM chapter WHERE project_id=? AND text<>'' ORDER BY no", (pid,))

    # 设定资料
    src = Path(__file__).resolve().parent.parent / "设定" / p["slug"]
    copied = []
    if src.exists():
        import shutil
        for f in sorted(src.glob("*")):
            if f.is_file() and f.suffix.lower() not in (".json",):
                shutil.copy2(f, root / "00_设定" / f.name)
                copied.append(f.name)
    (root / "00_设定" / "设定圣经.md").write_text(
        bible(db, pid, cfg).read_text(encoding="utf-8"), encoding="utf-8")

    # 文风卡：给作者自查用，写作包的完整指令不外泄
    tone = DB.jloads(p["tone"] if "tone" in p.keys() else "{}", {})
    if tone:
        from .prompts import render_tone
        t = ["# 文风卡", "", f"幽默浓度：{tone.get('humor', 0)}/5", "",
             "```", render_tone(tone), "```", ""]
        (root / "00_设定" / "02_文风.md").write_text("\n".join(t), encoding="utf-8")

    # 正文按卷分目录
    manifest = [["卷", "章号", "标题", "字数", "状态", "文件名"]]
    vol_count: dict[int, list[int]] = {}
    for r in rows:
        vno = int(r["volume_no"] or 0)
        vtitle = vols[vno]["title"] if vno in vols else ""
        d = root / _vol_dir(vno, vtitle) if vno else root
        d.mkdir(parents=True, exist_ok=True)
        body = (r["text"] or "").strip()
        if with_title:
            body = f"第{r['no']}章 {r['title']}\n\n{body}"
        fname = f"第{r['no']:04d}章_{_safe(r['title'] or '无题')}.txt"
        (d / fname).write_text(body, encoding="utf-8-sig")
        manifest.append([f"第{vno}卷 {vtitle}" if vno else "未分卷", str(r["no"]), r["title"] or "",
                         str(r["word_count"] or 0), r["status"] or "",
                         f"{_vol_dir(vno, vtitle)}/{fname}" if vno else fname])
        vol_count.setdefault(vno, []).append(r["word_count"] or 0)

    # 合订本（给自己备份、给平台整本导出）
    full = [f"# {p['title']}", ""]
    cur_v = None
    for r in rows:
        vno = int(r["volume_no"] or 0)
        if vno != cur_v and vno in vols:
            cur_v = vno
            full += [f"# 第{vols[vno]['no']}卷 {vols[vno]['title']}", ""]
        full += [f"## 第{r['no']}章 {r['title']}", "", (r["text"] or "").strip(), ""]
    (root / f"全书合订_{_safe(p['title'], 30)}.md").write_text("\n".join(full), encoding="utf-8")

    # 上传清单 CSV（Excel 直接打开，UTF-8 BOM）
    import csv
    import io
    buf = io.StringIO()
    csv.writer(buf).writerows(manifest)
    (root / "上传清单.csv").write_text(buf.getvalue(), encoding="utf-8-sig")

    # 上传说明
    pf = cfg.get("platform", {})
    total = sum(r["word_count"] or 0 for r in rows)
    per_day = int(pf.get("daily_target_words", 6000))
    complete = (pf.get("delivery") or "serial").lower() == "complete"
    lines = [f"# 《{p['title']}》上传说明", "",
             f"- 已完稿：{len(rows)} 章，{total:,} 字",
             f"- 目标平台：{pf.get('display', '番茄小说')}",
             f"- 交付方式：{'整本完本后一次性上传' if complete else '边写边更（连载）'}",
             f"- 单章规则：正文不少于 {pf.get('min_chapter_words', 1000)} 字，最多 {pf.get('max_chapter_words', 50000)} 字；"
             f"舒适区间 {pf.get('sweet_spot', [2400, 3200])[0]}–{pf.get('sweet_spot', [2400, 3200])[1]} 字",
             ""]

    if complete:
        expect = int(pf.get("planned_words") or 0)
        if expect:
            pct = total * 100.0 / expect
            lines.append(f"- 全书规划：{expect:,} 字 / {pf.get('planned_chapters', 1000)} 章，当前完成 {pct:.1f}%")
            lines.append("")
            if total < expect:
                lines.append(f"> **完本前不可上传**。还差 {expect - total:,} 字，"
                             f"约 {max(1, (expect - total) // max(1, per_day))} 个写作日（按日 {per_day:,} 字）。")
            else:
                lines.append("> 字数已达标，走下面的完本检查。")
            lines.append("")
        lines += ["## 完本交付检查（缺一项都不要传）", "",
                  "- [ ] 全部章节 `status=final`，没有 `planned` / `drafted` 残留",
                  "- [ ] 首尾咬合：开篇那个动作，在最后一章以同构的方式再出现一次",
                  "- [ ] 结局结构与 `00_设定/00_故事方向.md` 的结局节一致，没有中途改过",
                  "- [ ] 伏笔台账无 `open` 项，或已确认是给续作留的",
                  "- [ ] 人物档案没有「状态停在半路」的遗漏",
                  "- [ ] 全书通读：时间线、境界、称呼三样不许倒流",
                  "- [ ] 情绪配比达标：40 爽 / 25 笑 / 20 燃 / 15 泪，没有连写五章同一个情绪",
                  "- [ ] 每卷末都破了境界，且破境之后人和事都真的变好了（只有数字不算）",
                  "- [ ] 四位女主每人至少有一次「换成路人这一卷就过不去」的时刻",
                  ""]
        lines += ["## 怎么传", "",
                  "1. 完本前不要碰后台。先跑完上面的检查。",
                  "2. 建卷：按 `上传清单.csv` 的「卷」列，一本书有几十卷时先建卷再建章。",
                  "3. 建章：标题从 CSV 复制，正文从对应 txt 全选粘贴（txt 里只有正文，无章号标题）。",
                  "4. 全部上传后再点发布。中途发布等于把自己变成连载，白丢完本优势。",
                  ""]
    else:
        lines.append(f"- 全勤节奏：每日 {per_day:,} 字（约 {max(1, per_day // max(1, p['target_words'] or 3000))} 章）")
        lines.append(f"- 进入推荐池：连载签约作品需满 {pf.get('recommend_threshold_words', 80000):,} 字")
        lines.append("")
        if total < pf.get("recommend_threshold_words", 80000):
            need = pf.get("recommend_threshold_words", 80000) - total
            lines.append(f"> 距离推荐门槛还差 **{need:,} 字**，约 {need // max(1, per_day)} 天。")
            lines.append("")
        lines += ["## 怎么传", "",
                  "1. 打开作家后台 → 新建章节 → 标题从 `上传清单.csv` 复制，正文从对应 txt 全选粘贴。",
                  "2. txt 里只有正文，没有章号标题，避免和平台标题重复。",
                  "3. 一次不要传超过平台当日限额；`上传清单.csv` 里按卷排序，从第 1 章往后传。",
                  ""]
    (root / "上传说明.md").write_text("\n".join(lines), encoding="utf-8")

    # 卷纲速览
    if vols:
        vl = ["# 卷纲", ""]
        for v in vols.values():
            done = len(vol_count.get(v["no"], []))
            vl += [f"## 第{v['no']}卷 {v['title']}", "",
                   f"- 章节：第{v['from_ch']}–{v['to_ch']}章（已完稿 {done} 章）",
                   f"- 主题：{v['theme']}", f"- 走向：{v['synopsis']}", ""]
        (root / "00_设定" / "01_卷纲.md").write_text("\n".join(vl), encoding="utf-8")

    return root
