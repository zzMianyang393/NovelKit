"""创作辅助与策划运营工具集（全本地零依赖）：
- graph        : 角色关系 Mermaid 图 + 人物弧光 + 对手戏同场统计
- pacing       : 情绪与张力节奏曲线 + 连续平淡/过载预警
- dedupe       : 全书跨章重复度扫描（相似开头/相似章末/相似桥段）
- lint         : 独立去 AI 味诊断（按行号定位 + 改法建议）
- style-learn  : 从参考文本提取量化文风指纹
- titles       : 章节标题查重、长度分布与高频词统计
- blueprint    : 立项策划模板与提示词（对标拆解/平台规则/书名简介A-B/黄金三章）
- spinoff      : 番外/续作建书（复用主书世界观与人物静态档案，不污染主书）
"""
from __future__ import annotations

import json
import re
from collections import Counter
from itertools import combinations
from pathlib import Path
from typing import Any

from . import scorer
from .db import DB, now
from .textutil import truncate

RE_CJK = re.compile(r"[\u4e00-\u9fff]")
RE_SENT_SPLIT = re.compile(r"[。！？!?…]+")


def _cjk(text: str) -> str:
    return "".join(RE_CJK.findall(text or ""))


def _ngrams(text: str, n: int) -> set[str]:
    s = _cjk(text)
    if len(s) < n:
        return set()
    return {s[i : i + n] for i in range(len(s) - n + 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if not inter:
        return 0.0
    return inter / len(a | b)


# ---------------- 1. 角色关系图与对手戏统计 ----------------

def character_graph(db: DB, pid: int) -> str:
    chars = db.q(
        "SELECT id, name, role, status, importance, arc, first_chapter, last_chapter "
        "FROM character WHERE project_id=? ORDER BY importance DESC, id ASC",
        (pid,),
    )
    if not chars:
        return "还没有人物档案。"
    id_to_name = {c["id"]: c["name"] for c in chars}
    rels = db.q("SELECT a_id, b_id, kind, strength, note FROM relation WHERE project_id=? ORDER BY strength DESC", (pid,))

    out = ["【角色关系图（Mermaid）】", "```mermaid", "graph LR"]
    for c in chars[:24]:
        nid = f"C{c['id']}"
        label = f"{c['name']}" + (f"（{c['role'][:10]}）" if c["role"] else "")
        out.append(f'  {nid}["{label}"]')
    for r in rels:
        if r["a_id"] in id_to_name and r["b_id"] in id_to_name:
            lbl = (r["kind"] or "关联").replace('"', "'")
            out.append(f'  C{r["a_id"]} -->|"{lbl}({r["strength"]})"| C{r["b_id"]}')
    out.append("```")
    out.append("")

    # 人物弧光
    arcs = [c for c in chars if (c["arc"] or "").strip()]
    if arcs:
        out.append("【人物弧光】")
        for c in arcs[:15]:
            out.append(f"  {c['name']}（重要度{c['importance']}｜{c['status']}）：{truncate(c['arc'], 80)}")
        out.append("")

    # 同场对手戏统计（按 character_state 的 chapter_no 共现统计）
    rows = db.q(
        "SELECT s.chapter_no, c.name FROM character_state s "
        "JOIN character c ON c.id=s.character_id WHERE s.project_id=? AND s.chapter_no>0",
        (pid,),
    )
    by_ch: dict[int, set[str]] = {}
    appear: Counter[str] = Counter()
    for r in rows:
        by_ch.setdefault(int(r["chapter_no"]), set()).add(r["name"])
    pairs: Counter[tuple[str, str]] = Counter()
    for names in by_ch.values():
        for nm in names:
            appear[nm] += 1
        for a, b in combinations(sorted(names), 2):
            pairs[(a, b)] += 1

    if appear:
        out.append("【出场章数（Top 10）】")
        out.append("  " + "  ｜  ".join(f"{nm}:{cnt}章" for nm, cnt in appear.most_common(10)))
    if pairs:
        out.append("【同场对手戏（Top 10）】")
        for (a, b), cnt in pairs.most_common(10):
            out.append(f"  {a} × {b}：{cnt} 章同场")
    return "\n".join(out).rstrip()


# ---------------- 2. 情绪与张力节奏曲线 ----------------

PAYOFF_BEATS = {"小爽", "大爽", "反转", "高潮", "爽点", "爆点"}


def pacing_report(db: DB, pid: int, start: int = 1, end: int = 9999) -> str:
    rows = db.q(
        "SELECT no, title, outline FROM chapter WHERE project_id=? AND no>=? AND no<=? ORDER BY no",
        (pid, start, end),
    )
    if not rows:
        return "指定范围内没有章节。"
    out = [f"情绪与节奏曲线（第 {rows[0]['no']}–{rows[-1]['no']} 章）", "─" * 58]
    dry_streak = 0
    high_streak = 0
    warnings: list[str] = []
    has_meta = False

    for r in rows:
        o = DB.jloads(r["outline"], {})
        tension = int(o.get("tension") or 0)
        beat = str(o.get("beat_type") or "").strip()
        if tension or beat:
            has_meta = True
        bar = ("█" * min(10, max(0, tension))).ljust(10, "░") if tension else "·" * 10
        tag = f"[{beat}]" if beat else ""
        out.append(f"第{r['no']:03d}章 {bar} {tension:>2d}/10 {tag:<6s} {truncate(r['title'] or o.get('title') or '', 22)}")

        if beat in PAYOFF_BEATS or tension >= 7:
            dry_streak = 0
        else:
            dry_streak += 1
            if dry_streak == 4:
                warnings.append(f"⚠ 第 {r['no'] - 3}–{r['no']} 章连续 4 章缺乏爽点/反转或高张力，注意防平淡弃书")

        if tension >= 8:
            high_streak += 1
            if high_streak == 3:
                warnings.append(f"⚠ 第 {r['no'] - 2}–{r['no']} 章连续 3 章张力 ≥ 8，建议穿插一拍日常/余波缓冲")
        else:
            high_streak = 0

    if not has_meta:
        out.append("\n提示：大纲 JSON 里加上 \"tension\": 1-10 与 \"beat_type\": \"铺垫|小爽|大爽|虐点|反转\" 后即可自动绘制曲线与预警。")
    elif warnings:
        out += ["", "【节奏预警】"] + [f"  {w}" for w in warnings]
    else:
        out.append("\n✓ 节奏分布均衡，无连续平淡或连续过载预警。")
    return "\n".join(out)


# ---------------- 3. 全书跨章重复度扫描 ----------------

def dedupe_report(db: DB, pid: int, threshold: float = 0.22) -> str:
    rows = db.q("SELECT no, title, text FROM chapter WHERE project_id=? AND text<>'' ORDER BY no", (pid,))
    if len(rows) < 2:
        return "至少需要 2 章正文才能做跨章重复度扫描。"

    data = []
    for r in rows:
        txt = r["text"] or ""
        data.append({
            "no": int(r["no"]),
            "title": r["title"] or "",
            "open": _ngrams(txt[:260], 4),
            "close": _ngrams(txt[-220:], 4),
            "body": _ngrams(txt, 5),
        })

    open_hits, close_hits, body_hits = [], [], []
    for i in range(len(data)):
        for j in range(i + 1, len(data)):
            a, b = data[i], data[j]
            so = _jaccard(a["open"], b["open"])
            if so >= threshold:
                open_hits.append((so, a["no"], b["no"], a["title"], b["title"]))
            sc = _jaccard(a["close"], b["close"])
            if sc >= threshold:
                close_hits.append((sc, a["no"], b["no"], a["title"], b["title"]))
            sb = _jaccard(a["body"], b["body"])
            if sb >= threshold * 0.75:
                body_hits.append((sb, a["no"], b["no"], a["title"], b["title"]))

    open_hits.sort(reverse=True)
    close_hits.sort(reverse=True)
    body_hits.sort(reverse=True)

    out = [f"全书跨章重复度扫描（共 {len(rows)} 章，阈值 {threshold:.0%}）", "─" * 58]
    if not (open_hits or close_hits or body_hits):
        out.append("✓ 未发现高度雷同的开头、章末或正文桥段。")
        return "\n".join(out)

    def _fmt(label: str, items: list) -> None:
        if not items:
            return
        out.append(f"【{label}】")
        for sim, n1, n2, t1, t2 in items[:10]:
            out.append(f"  {sim:.1%}  第{n1}章《{t1}》 ↔ 第{n2}章《{t2}》")
        out.append("")

    _fmt("相似开头", open_hits)
    _fmt("相似章末", close_hits)
    _fmt("相似正文桥段", body_hits)
    return "\n".join(out).rstrip()


# ---------------- 4. 独立去 AI 味诊断 ----------------

def lint_text(text: str) -> dict[str, Any]:
    """按行号定位 AI 腔、说明书旁白、套话、畸形标点与连段同词起首。"""
    lines = (text or "").replace("\r\n", "\n").splitlines()
    findings: list[dict[str, Any]] = []
    prev_head = ""

    for idx, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        for pat_name, rx, tip in [
            ("畸形标点", scorer.RE_BAD_PUNCT, "清理 `——。`、`？！`、`！！`、`。。` 等畸形标点"),
            ("日式引号", scorer.RE_JP_QUOTES, "改用中文弯引号 `“”`"),
            ("AI高频副词", scorer.AI_ADVERBS, "删掉“瞬间/骤然/缓缓/猛然”等副词，直接写具体动作"),
            ("章末总结腔", scorer.ENDING_SUMMARY_SLOP, "删掉预告式空话，用具体画面或未解悬念收尾"),
            ("出戏现代梗", scorer.MODERN_AI_SLANG, "替换为贴合世界观的表达"),
        ]:
            hits = rx.findall(s)
            if hits:
                findings.append({"line": idx, "kind": pat_name, "hits": hits[:4], "excerpt": truncate(s, 50), "fix": tip})
        for sp_name, sp_rx, _ in scorer.SPOONFEED_PATTERNS:
            hits = sp_rx.findall(s)
            if hits:
                findings.append({
                    "line": idx, "kind": sp_name, "hits": hits[:3], "excerpt": truncate(s, 50),
                    "fix": "不要用旁白替读者解释心理或震惊，改为神态/动作/台词外化",
                })
        # 连续段落同词起首
        head = s[:2]
        if len(head) == 2 and head == prev_head and not head.startswith("“"):
            findings.append({
                "line": idx, "kind": "连段同词起首", "hits": [head], "excerpt": truncate(s, 50),
                "fix": f"连续两段都以「{head}」开头，调整本段起笔主语或切入动作",
            })
        prev_head = head

    return {"total": len(findings), "findings": findings}


def render_lint(res: dict[str, Any]) -> str:
    if not res["findings"]:
        return "✓ 去 AI 味诊断通过，未检出明显 AI 腔、套话或畸形标点。"
    out = [f"去 AI 味诊断：共发现 {res['total']} 处可打磨点", "─" * 58]
    for f in res["findings"][:30]:
        hits = "、".join(str(x) for x in f["hits"])
        out.append(f"  L{f['line']:<4d} [{f['kind']}] 命中「{hits}」  →  {f['excerpt']}")
        out.append(f"        改法：{f['fix']}")
    if res["total"] > 30:
        out.append(f"  …… 其余 {res['total'] - 30} 处已省略")
    return "\n".join(out)


# ---------------- 5. 文风样本学习 ----------------

def learn_style(texts: list[str], slug: str = "", save: bool = True) -> dict[str, Any]:
    """从参考文本提取量化文风指纹，并可选保存到 设定/<slug>/style_profile.json。"""
    paras = [ln.strip() for t in texts for ln in (t or "").replace("\r\n", "\n").splitlines()
             if ln.strip() and not ln.strip().startswith("#")]
    if not paras:
        raise ValueError("参考样本文本为空")
    sents = [s.strip() for p in paras for s in RE_SENT_SPLIT.split(p) if len(_cjk(s)) >= 2]
    para_lens = [len(_cjk(p)) for p in paras]
    sent_lens = [len(_cjk(s)) for s in sents] or [1]
    dlg_cnt = sum(1 for p in paras if "“" in p or '"' in p)
    short_para = sum(1 for n in para_lens if n <= 40)
    full = "\n".join(paras)
    total_cjk = max(1, len(_cjk(full)))

    profile = {
        "sample_chars": total_cjk,
        "paragraphs": len(paras),
        "avg_sentence_chars": round(sum(sent_lens) / len(sent_lens), 1),
        "avg_paragraph_chars": round(sum(para_lens) / len(para_lens), 1),
        "short_paragraph_ratio": round(short_para / len(paras), 3),
        "dialogue_para_ratio": round(dlg_cnt / len(paras), 3),
        "exclamation_per_1k": round((full.count("！") + full.count("!")) / total_cjk * 1000, 1),
        "dash_per_1k": round(full.count("——") / total_cjk * 1000, 1),
        "guidelines": [],
    }
    g = profile["guidelines"]
    g.append(f"句长控制：平均每句约 {profile['avg_sentence_chars']} 字"
             + ("（偏短促凌厉）" if profile["avg_sentence_chars"] < 16 else "（偏舒展沉稳）" if profile["avg_sentence_chars"] > 26 else "（长短适中）"))
    g.append(f"段落呼吸：平均每段约 {profile['avg_paragraph_chars']} 字，短段（≤40字）占 {profile['short_paragraph_ratio']:.0%}")
    g.append(f"对话密度：含对白段落占 {profile['dialogue_para_ratio']:.0%}")
    g.append(f"标点克制：每千字感叹号约 {profile['exclamation_per_1k']} 次、破折号约 {profile['dash_per_1k']} 次")

    if save and slug:
        p = Path("设定") / slug / "style_profile.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        profile["saved_to"] = str(p)
    return profile


# ---------------- 6. 章节标题查重与风格统计 ----------------

def analyze_titles(db: DB, pid: int) -> str:
    rows = db.q("SELECT no, title FROM chapter WHERE project_id=? ORDER BY no", (pid,))
    if not rows:
        return "还没有章节标题。"
    out = [f"章节标题体检（共 {len(rows)} 章）", "─" * 54]
    by_title: dict[str, list[int]] = {}
    bad_len: list[str] = []
    bigrams: Counter[str] = Counter()

    for r in rows:
        t = (r["title"] or "").strip()
        if not t:
            bad_len.append(f"第{r['no']}章（无标题）")
            continue
        by_title.setdefault(t, []).append(int(r["no"]))
        if len(t) < 3 or len(t) > 18:
            bad_len.append(f"第{r['no']}章《{t}》（{len(t)}字）")
        c = _cjk(t)
        for i in range(len(c) - 1):
            bigrams[c[i : i + 2]] += 1

    dups = [(t, ns) for t, ns in by_title.items() if len(ns) > 1]
    if dups:
        out.append("【重复标题】")
        for t, ns in dups:
            out.append(f"  《{t}》重复出现在第 {', '.join(str(x) for x in ns)} 章")
    else:
        out.append("✓ 无重复标题")
    if bad_len:
        out.append(f"【长度异常（<3 或 >18 字，共 {len(bad_len)} 章）】")
        out.append("  " + "、".join(bad_len[:10]))
    hot = [(w, n) for w, n in bigrams.most_common(10) if n >= 3]
    if hot:
        out.append("【标题高频词（≥3次，注意避免模板化）】")
        out.append("  " + "  ｜  ".join(f"{w}({n}次)" for w, n in hot))
    return "\n".join(out)


# ---------------- 7. 立项策划模板 ----------------

PLATFORM_RULES = {
    "fanqie": "番茄小说：推荐看重前 3 章黄金留存、10 万字首秀验证、日更 4000–6000 字（2 章/天）；单章建议 2400–3200 字，钩子密度高、节奏明快。",
    "qidian": "起点中文网：看重题材差异化、世界观扎实、人物立得住；30 万字左右上架，单章可 3000–4000 字，允许更深铺垫但仍需清晰卖点。",
    "other": "通用连载平台：保持稳定更新与清晰的卷级高潮节奏，前 3 章快速确立主角目标与核心冲突。",
}


def generate_blueprint(project: dict, cfg: dict) -> Path:
    """在 设定/<slug>/00_立项策划.md 生成标准立项策划模板（若已存在则不覆盖）。"""
    slug = project["slug"]
    out = Path("设定") / slug / "00_立项策划.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    pf_key = (project.get("platform") or cfg.get("platform", {}).get("name") or "fanqie").lower()
    pf_tip = PLATFORM_RULES.get(pf_key, PLATFORM_RULES["other"])

    content = f"""# 《{project['title']}》立项策划案

- 项目 slug：`{slug}`
- 题材类型：{project.get('genre') or '待定'}
- 目标平台：{pf_tip}
- 核心前提：{project.get('premise') or '待补充'}

---

## 一、市场定位与对标拆解

| 维度 | 对标作品 A | 对标作品 B | 本书差异化定位 |
|---|---|---|---|
| 核心卖点 / 金手指 | | | |
| 开篇 3 章节奏 | | | |
| 爽点密度与类型 | | | |
| 读者核心情绪 | | | |
| 更新与篇幅预期 | | | |

---

## 二、书名与简介 A/B 候选

### 书名候选
- 方案 A（直给卖点型）：
- 方案 B（反差钩子型）：
- 方案 C（氛围意象型）：

### 简介候选
- **版本 A（强冲突开局）**：
- **版本 B（人设+反差+悬念）**：

### 封面一句话文案
-

---

## 三、黄金三章设计

| 章号 | 核心目标 | 冲突 / 危机 | 爽点或反差 | 章末钩子 | 张力(1-10) |
|---|---|---|---|---|---|
| 第1章 | | | | | 8 |
| 第2章 | | | | | 8 |
| 第3章 | | | | | 9 |

---

## 四、全书主线骨架与卷数规划

| 阶段 | 卷名 | 章数区间 | 卷核心矛盾 | 卷末大高潮 | 爽/虐基调 |
|---|---|---|---|---|---|
| 开篇立局 | 第一卷 | 1–100 | | | |
| 扩张升级 | 第二卷 | 101–250 | | | |
| 中盘转折 | 第三卷 | 251–400 | | | |
| 终局收束 | 终卷 | 401–500 | | | |

---

## 五、核心人物弧光与对手戏配比

| 人物 | 定位 | 初始状态 | 核心成长弧光 | 主要对手戏对象 |
|---|---|---|---|---|
| | 主角 | | | |
| | 核心配角/女主 | | | |
| | 第一卷反派 | | | |
"""
    if not out.exists():
        out.write_text(content, encoding="utf-8")
    return out


# ---------------- 8. 番外 / 续作管理 ----------------

def create_spinoff(db: DB, src_pid: int, new_slug: str, new_title: str, genre: str = "") -> dict[str, Any]:
    """从主书复制世界观与人物静态档案建番外/续作新项目（不复制正文章节与时间线）。"""
    src = db.one("SELECT * FROM project WHERE id=?", (src_pid,))
    if not src:
        raise ValueError("源项目不存在")
    if db.project(new_slug):
        raise ValueError(f"目标项目 slug `{new_slug}` 已存在")
    meta = {"spinoff_of": src["slug"], "spinoff_from_title": src["title"]}
    new_pid = db.create_project(
        new_slug, new_title,
        genre=genre or src["genre"],
        premise=f"《{src['title']}》番外/续作",
        style=src["style"], pov=src["pov"],
        target_words=src["target_words"],
        tone=DB.jloads(src["tone"], {}),
        platform=src["platform"],
        meta=meta,
    )
    w_cnt = 0
    for w in db.q("SELECT * FROM world_entry WHERE project_id=?", (src_pid,)):
        db.ex(
            """INSERT INTO world_entry(project_id,category,name,aliases,detail,rules,importance,first_chapter,updated_at)
               VALUES(?,?,?,?,?,?,?,0,?)""",
            (new_pid, w["category"], w["name"], w["aliases"], w["detail"], w["rules"], w["importance"], now()),
        )
        w_cnt += 1
    c_cnt = 0
    for c in db.q("SELECT * FROM character WHERE project_id=?", (src_pid,)):
        db.ex(
            """INSERT INTO character(project_id,name,aliases,role,status,appearance,personality,background,
               disclosures,goal,secret,speech,notes,first_chapter,last_chapter,importance,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?,?)""",
            (new_pid, c["name"], c["aliases"], c["role"], c["status"], c["appearance"], c["personality"],
             c["background"], c["disclosures"], c["goal"], c["secret"], c["speech"], c["notes"],
             c["importance"], now()),
        )
        c_cnt += 1
    db.commit()
    from .memory import reindex_all
    reindex_all(db, new_pid)
    return {"slug": new_slug, "pid": new_pid, "world_entries": w_cnt, "characters": c_cnt}
