"""命令行入口。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

from . import agents, report, review
from .config import CONFIG_PATH, ROOT, active_slug, load_config, path_of, read_state, save_config, write_state
from .context import build_context, render_outline
from .db import CURRENT_VERSION as CURRENT_DB_VERSION, DB, now
from .knowledge import (
    ConcurrencyError,
    ExtractionError,
    apply_extraction,
    apply_extraction_checked,
    chapter_text_hash,
    pending_extract_chapters,
    rebuild_from_chapter,
    revert_chapter,
    revise_chapter_atomic,
    save_chapter_text,
    seed_bible,
)
from .llm import LLMError, build_llm
from .profile import load_profile, load_v1_reference
from .memory import reindex_all, render_hits, search, search_simple
from .pipeline import PipelineError, next_chapter_no, run_batch, run_chapter, save_chapter_file
from .textutil import clean, truncate, word_count

BANNER = r"""
  ┌─────────────────────────────────────────────┐
  │   NovelKit · 全自动长篇小说创作台            │
  │   人物 / 时间线 / 世界观 / 伏笔 / 摘要 / 检索 │
  └─────────────────────────────────────────────┘
"""


# ---------------- 公共 ----------------

_OPEN_DBS: list[DB] = []


def _ctx(args, need_llm: bool = False, *, readonly: bool = False):
    cfg = load_config()
    if getattr(args, "provider", None):
        cfg["llm"]["provider"] = args.provider
    if getattr(args, "model", None):
        cfg["llm"]["model"] = args.model
        cfg["llm"]["extract_model"] = ""
    if getattr(args, "context_chars", None):
        cfg["writing"]["context_chars"] = args.context_chars
    db_path = Path(args.db) if getattr(args, "db", None) else path_of(cfg, "db")
    db = DB(db_path, readonly=readonly)
    _OPEN_DBS.append(db)
    slug = active_slug(cfg, getattr(args, "project", "") or "")
    if not slug:
        print("还没有项目。运行 `python novel.py new --title \"书名\"` 创建。")
        raise SystemExit(2)
    p = db.project(slug)
    if not p:
        print(f"项目 `{slug}` 不存在。用 `python novel.py projects` 查看。")
        raise SystemExit(2)
    p = dict(p)
    llm = None
    if need_llm:
        try:
            llm = build_llm(cfg)
        except LLMError as e:
            print(f"[错误] {e}")
            raise SystemExit(3)
    return cfg, db, p["id"], p, llm


def _slugify(s: str) -> str:
    s = s.strip().lower()
    s = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", s)
    return s.strip("-") or f"novel-{int(time.time())}"


# ---------------- 命令 ----------------

def cmd_setup(args) -> int:
    cfg = load_config()
    print(BANNER)
    print("配置模型接口（兼容 OpenAI 协议，DeepSeek / Moonshot / 通义 / Ollama 均可）")
    print("— 直接回车表示保留括号里的默认值 —\n")

    def ask(label, cur, secret=False):
        tip = "****" if secret and cur else (cur or "")
        try:
            v = input(f"  {label} [{tip}]: ").strip()
        except EOFError:
            v = ""
        return v or cur

    base = args.base_url or ask("Base URL", cfg["llm"]["base_url"])
    model = args.model or ask("模型名", cfg["llm"]["model"])
    key = args.key or ""
    if not key:
        try:
            key = input("  API Key [不回显，可留空用环境变量 NOVEL_API_KEY]: ").strip()
        except EOFError:
            key = ""
    env_name = cfg["llm"].get("api_key_env") or "NOVEL_API_KEY"
    cfg["llm"].update({"provider": "openai", "base_url": base.rstrip("/"), "model": model,
                       "api_key_env": env_name})
    if key:
        # 写入用户级环境变量提示，不落盘明文
        os.environ[env_name] = key
        _persist_key_hint(env_name)
    save_config(cfg)
    print(f"\n已写入 {CONFIG_PATH}")
    print(f"API Key 请设置为用户环境变量 {env_name}（本次会话已临时生效）。")
    print("离线验证流程可用：python novel.py auto --to 3 --provider mock")
    return 0


def _persist_key_hint(env_name: str) -> None:
    hint = ROOT / "data" / "env_hint.txt"
    hint.parent.mkdir(parents=True, exist_ok=True)
    hint.write_text(
        f"# 把下面这行加入系统环境变量（Windows: setx {env_name} \"你的Key\"）\n"
        f"{env_name}=你的Key\n", encoding="utf-8")


def cmd_new(args) -> int:
    cfg = load_config()
    db = DB(path_of(cfg, "db"))
    title = args.title
    if not title:
        print("需要书名：python novel.py new --title \"书名\"")
        return 2
    slug = args.slug or _slugify(title)
    if db.project(slug):
        print(f"项目 `{slug}` 已存在。用 --slug 指定别的名字，或 `python novel.py use {slug}`。")
        return 2
    premise = args.premise or ""
    if args.idea:
        p = Path(args.idea)
        if p.exists():
            premise = ((premise + "\n" if premise else "") + p.read_text(encoding="utf-8").strip())[:2000]
        else:
            print(f"[警告] 找不到 {p}，忽略")
    genre = args.genre or ""
    style = args.style or "冷峻克制，画面感强，对白有潜台词，避免翻译腔"
    tone = {}
    if args.tone:
        tp = Path(args.tone)
        if tp.exists():
            try:
                tone = json.loads(tp.read_text(encoding="utf-8"))
            except Exception as e:  # noqa: BLE001
                print(f"[警告] 文风文件解析失败：{e}")
        else:
            print(f"[警告] 找不到文风文件 {tp}，忽略")
    pid = db.create_project(slug, title, genre=genre, premise=premise, style=style,
                           pov=args.pov, target_words=args.words, tone=tone,
                           platform=args.platform)
    cfg["active_project"] = slug
    save_config(cfg)
    st = read_state()
    st["active_project"] = slug
    write_state(st)
    print(BANNER)
    print(f"已创建《{title}》  (slug: {slug})")
    if not premise:
        print("提示：用 --idea 指定一个设定文件，或 --premise \"一句话简介\"，规划质量会好很多。")
    print("\n下一步：")
    print(f"  python novel.py plan --chapters 12          # 生成大纲")
    print(f"  python novel.py auto --to 5                 # 全自动写 5 章")
    return 0


def cmd_use(args) -> int:
    cfg = load_config()
    db = DB(path_of(cfg, "db"))
    p = db.project(args.slug)
    if not p:
        print(f"没有项目 `{args.slug}`")
        return 2
    cfg["active_project"] = args.slug
    save_config(cfg)
    st = read_state()
    st["active_project"] = args.slug
    write_state(st)
    print(f"当前项目：《{p['title']}》")
    return 0


def cmd_projects(args) -> int:
    cfg = load_config()
    db = DB(path_of(cfg, "db"))
    rows = db.projects()
    if not rows:
        print("还没有项目。")
        return 0
    cur = active_slug(cfg)
    for r in rows:
        done = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND text<>''", (r["id"],), 0)
        mark = "*" if r["slug"] == cur else " "
        print(f"{mark} {r['slug']:<24}{r['title']:<20}{done} 章")
    return 0


def cmd_status(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    print(report.status(db, pid))
    return 0


def cmd_plan(args) -> int:
    cfg, db, pid, p, llm = _ctx(args, need_llm=True)
    n = args.chapters or 12
    start = args.start or (db.val("SELECT MAX(no) FROM chapter WHERE project_id=?", (pid,), 0) or 0) + 1
    print(f"[规划] 生成第 {start}–{start + n - 1} 章大纲…（{llm.name}）")
    try:
        out = agents.generate_outline(db, pid, llm, p, n, start_no=start)
    except Exception as e:  # noqa: BLE001
        print(f"[失败] {e}")
        return 1
    for c in out:
        o = c["outline"]
        print(f"  第{c['no']:>2}章 {c['title']}  ｜ {truncate(o.get('goal', ''), 40)}")
    print(f"\n共 {len(out)} 章大纲已入库。")
    return 0


def cmd_write(args) -> int:
    cfg, db, pid, p, llm = _ctx(args, need_llm=True)
    stream = not args.no_stream
    if args.chapter:
        try:
            r = run_chapter(db, pid, p, cfg, llm, args.chapter, stream=stream,
                            force=args.force, auto_plan=args.plan_ahead)
        except PipelineError as e:
            print(f"[失败] {e}")
            return 1
        return 1 if r.get("extract_failed") else 0
    n = args.chapters or 1
    res = run_batch(db, pid, p, cfg, llm, n, start=args.start, stream=stream, force=args.force,
                    auto_plan=args.plan_ahead, stop_on_flag=args.stop_on_flag)
    return 1 if res.get("stopped_on_extract_error") or res.get("stopped_on_error") else 0


def cmd_auto(args) -> int:
    cfg, db, pid, p, llm = _ctx(args, need_llm=True)
    nxt = next_chapter_no(db, pid)
    if args.to:
        count = max(0, args.to - nxt + 1)
    else:
        count = args.chapters or 1
    if count <= 0:
        print(f"已经写到第{nxt - 1}章，第{args.to}章之前都完成了。")
        return 0
    print(f"[全自动] 从第{nxt}章开始，共 {count} 章（模型：{llm.name}）")
    print("         流程：上下文装配 → 写作 → 一致性审稿 → 修订 → 档案抽取 → 入库 → 滚动摘要")
    res = run_batch(db, pid, p, cfg, llm, count, start=nxt, stream=not args.no_stream,
                    force=args.force, auto_plan=args.plan_ahead, stop_on_flag=args.stop_on_flag)
    print(report.status(db, pid))
    return 1 if res.get("stopped_on_extract_error") or res.get("stopped_on_error") else 0


def cmd_brief(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    no = args.chapter or next_chapter_no(db, pid)
    ctx = build_context(db, pid, no, cfg, p)
    print(f"═ 第{no}章 写作包 ｜ 共 {ctx['chars']} 字 ｜ 目标 {ctx['words']} 字 ═\n")
    for key in ("book", "outline", "recap", "characters", "world", "timeline", "foreshadow", "history"):
        body = (ctx["sections"].get(key) or "").strip()
        if body:
            label = {"book": "本书", "outline": "本章大纲", "recap": "前情提要", "characters": "人物档案",
                     "world": "世界观", "timeline": "时间线", "foreshadow": "伏笔", "history": "历史片段"}[key]
            print(f"【{label}】\n{body}\n")
    return 0


def cmd_search(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    hits = search(db, pid, args.query, k=args.limit, before_chapter=args.before)
    if not hits and not args.before:
        hits = search_simple(db, pid, args.query, args.limit)
    if not hits:
        print("没有找到相关内容。")
        return 0
    print(f"检索「{args.query}」，命中 {len(hits)} 条：\n")
    print(render_hits(hits, 320))
    return 0


def cmd_ask(args) -> int:
    cfg, db, pid, p, llm = _ctx(args, need_llm=True)
    hits = search(db, pid, args.query, k=8)
    if not hits:
        hits = search_simple(db, pid, args.query, 8)
    if not hits:
        print("记忆库里没有相关资料。")
        return 0
    print(f"\n（依据 {len(hits)} 条记忆作答）\n")
    agents.ask(llm, args.query, hits)   # 流式直接输出，不再二次打印
    return 0


def cmd_char(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    print(report.characters(db, pid, args.name or "", args.limit))
    return 0


def cmd_timeline(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    print(report.timeline(db, pid, args.start, args.end, args.limit))
    return 0


def cmd_fs(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    if args.health:
        from . import insight
        last = db.val("SELECT MAX(no) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0) or 0
        print(insight.render_health(db, pid, last, args.dormant))
        return 0
    print(report.foreshadows(db, pid, args.open))
    return 0

def cmd_recap(args) -> int:
    from . import insight
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(insight.recap(db, pid, args.at, recent=args.recent, dormant_after=args.dormant))
    return 0


def cmd_ledger(args) -> int:
    from . import insight
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(insight.ledger(db, pid, args.subject, args.name))
    return 0



def cmd_world(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    print(report.world(db, pid, args.category or ""))
    return 0


def cmd_summary(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    print(report.summaries(db, pid, args.level or "all"))
    return 0


def cmd_flags(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    if args.resolve:
        db.ex("UPDATE flag SET resolved=1 WHERE project_id=? AND id=?", (pid, args.resolve))
        db.commit()
        print(f"已标记问题 #{args.resolve} 为已处理。")
        return 0
    print(report.flags(db, pid, args.all))
    return 0


def cmd_outline(args) -> int:
    """从外部文件导入大纲（无需 API Key）。"""
    cfg, db, pid, p, _ = _ctx(args)
    path = Path(args.file)
    if not path.exists():
        print(f"找不到文件：{path}")
        return 2
    raw = json.loads(path.read_text(encoding="utf-8"))
    chapters = raw.get("chapters") if isinstance(raw, dict) else raw
    try:
        out = agents.store_outline(db, pid, chapters, args.start or None)
    except Exception as e:  # noqa: BLE001
        print(f"[失败] {e}")
        return 1
    for c in out:
        print(f"  第{c['no']:>2}章 {c['title']}  ｜ {truncate(c['outline'].get('goal', ''), 40)}")
    print(f"\n共 {len(out)} 章大纲已入库。")
    return 0


def cmd_prompt(args) -> int:
    """导出某一步骤的完整提示词，交给外部模型（或当前对话）执行。"""
    from . import prompts as P

    cfg, db, pid, p, _ = _ctx(args, readonly=args.task == "review")
    no = args.chapter or next_chapter_no(db, pid)
    task = args.task
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    outline_text = render_outline(DB.jloads(ch["outline"], {})) if ch else ""

    if task == "review":
        draft_dir = getattr(args, "draft_dir", "") or (str(Path(args.file).parent) if args.file else "")
        system, user = review.build_prompt(db, pid, p, cfg, no, review.get_text(ch, args.file), draft_dir=draft_dir or None)
    elif task == "plan":
        system, user = agents.plan_prompt(db, pid, p, args.count or 5, no)
    elif task == "write":
        if not ch:
            print(f"第{no}章没有大纲。先 `outline --file` 导入，或用模型生成。")
            return 2
        ctx = build_context(db, pid, no, cfg, p)
        system, user = P.WRITER_SYS, P.writer_user(ctx)
    elif task in ("extract", "critique"):
        if not ch or not (ch["text"] or "").strip():
            print(f"第{no}章还没有正文，无法生成{task}提示词。先 `ingest --chapter {no} --file 草稿.md`。")
            return 2
        if task == "extract":
            system, user = agents.extract_prompt(db, pid, p, no, outline_text, ch["text"])
        else:
            ctx = build_context(db, pid, no, cfg, p)
            system, user = P.CRITIC_SYS, P.critic_user(critic_context(db, pid, no, ctx), ch["text"])
    else:
        print("未知任务")
        return 2

    body = f"=== SYSTEM ===\n{system}\n\n=== USER ===\n{user}\n"
    if args.out:
        out = Path(args.out)
    else:
        base = path_of(cfg, "db").parent.parent / ".workbuddy" / "tmp"
        out = base / f"prompt_ch{no}_{task}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body, encoding="utf-8")
    print(f"已导出 {task} 提示词：{out}（{len(body)} 字）")
    if task == "extract":
        print("按其中 JSON 结构输出到文件后：python novel.py apply --chapter %d --file 结果.json" % no)
    return 0


def cmd_review(args) -> int:
    mode = getattr(args, "mode", "editor") or "editor"
    need_llm = not args.result and not getattr(args, "prompt_out", "")
    cfg, db, pid, project, llm = _ctx(args, need_llm=need_llm, readonly=True)
    chapter = db.one("SELECT text FROM chapter WHERE project_id=? AND no=?", (pid, args.chapter))
    body = review.get_text(chapter, args.file)
    draft_dir = getattr(args, "draft_dir", "") or (str(Path(args.file).parent) if args.file else "")
    if getattr(args, "prompt_out", ""):
        system, user = review.build_prompt(
            db, pid, project, cfg, args.chapter, body, mode=mode, draft_dir=draft_dir or None
        )
        out_path = Path(args.prompt_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(f"[SYSTEM]\n{system}\n\n[USER]\n{user}\n", encoding="utf-8")
        print(f"审阅提示词（{mode} 模式）已导出：{out_path}")
        return 0
    if args.result:
        data = json.loads(Path(args.result).read_text(encoding="utf-8-sig"))
        validated = review.validate(data, body, mode=mode, chapter_no=args.chapter)
        result = review.check_items(db, pid, project, args.chapter, body, validated)
    else:
        result = review.run(llm, db, pid, project, cfg, args.chapter, body, mode=mode, draft_dir=draft_dir or None)
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0


def cmd_ingest(args) -> int:
    """把外部写好的正文收进库里（保留你/别的模型写的正文）。"""
    cfg, db, pid, p, _ = _ctx(args)
    path = Path(args.file)
    if not path.exists():
        print(f"找不到文件：{path}")
        return 2
    raw = path.read_text(encoding="utf-8")
    title = args.title or ""
    m = re.match(r"^\s*#*\s*第[零一二三四五六七八九十百千\d]+[章回]\s*(.*)$", raw.split("\n", 1)[0])
    if m and m.group(1).strip():
        title = title or m.group(1).strip()[:40]
    text = clean(raw)
    no = args.chapter or next_chapter_no(db, pid)
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if ch and (ch["text"] or "").strip() and not args.force:
        print(f"第{no}章已有正文（{ch['word_count']}字）。要覆盖加 --force。")
        return 2
    final_title = title or (ch["title"] if ch else "")
    if not getattr(args, "no_gate", False):
        from . import scorer
        outline_dict = DB.jloads(ch["outline"], {}) if ch else {}
        prev_rows = db.q(
            "SELECT no, title, text FROM chapter WHERE project_id=? AND no>=? AND no<? AND text<>'' ORDER BY no",
            (pid, max(1, no - 5), no),
        )
        prev_texts = [(int(r["no"]), f"# 第{r['no']}章 {r['title']}\n\n{r['text']}") for r in prev_rows]
        min_sc = int(getattr(args, "min_score", scorer.DEFAULT_MIN_SCORE) or scorer.DEFAULT_MIN_SCORE)
        has_hdr = raw.lstrip().startswith("#")
        full_raw = raw if has_hdr else f"# 第{no}章 {final_title}\n\n{raw}"
        v1_ref = "" if getattr(args, "no_v1_check", False) else load_v1_reference(load_profile(p["slug"]), no)
        dead_rows = db.q(
            "SELECT name FROM character WHERE project_id=? AND status='dead' AND last_chapter>0 AND last_chapter<?",
            (pid, no),
        )
        dead_names = [r["name"] for r in dead_rows]
        rep = scorer.score_chapter(
            full_raw,
            slug=p["slug"],
            chapter_no=no,
            outline=outline_dict,
            prev_texts=prev_texts,
            min_score=min_sc,
            has_header=True,
            v1_reference_text=v1_ref,
            dead_characters=dead_names,
        )
        print(scorer.format_score_report(rep, verbose=True))
        if not rep["passed"]:
            print(f"\n[门禁拦截] 第{no}章评分 {rep['score']}/{min_sc}（红线 {len(rep['vetoes'])} 条），未达标！已自动阻断入库，必须按上方处方重写后再 ingest。")
            return 4
    save_chapter_text(db, pid, no, text, final_title)
    try:
        save_chapter_file(cfg, no, final_title, text, p["slug"])
    except OSError as e:
        print(f"[副本失败] 第{no}章正文已入库，但写入副本文件失败：{e}")
        print(f"          可重试命令：python novel.py sync-files --chapter {no}")
    wc = word_count(text)
    print(f"已收第{no}章正文：{wc} 字，已建索引。")
    print(f"下一步：python novel.py prompt --chapter {no} --task extract  →  apply --chapter {no} --file 结果.json")
    return 0


def cmd_score(args) -> int:
    """对单章、区间或草稿目录运行签约级 100 分制质量门禁评分。"""
    from . import scorer

    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    min_sc = int(args.min_score or scorer.DEFAULT_MIN_SCORE)

    if args.file:
        fpath = Path(args.file)
        if not fpath.exists():
            print(f"找不到文件：{fpath}")
            return 2
        raw = fpath.read_text(encoding="utf-8")
        no = args.chapter
        if not no:
            m = re.search(r"ch(\d+)", fpath.name)
            if m:
                no = int(m.group(1))
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no)) if no else None
        outline_dict = DB.jloads(ch["outline"], {}) if ch else {}
        prev_texts: list[tuple[int, str]] = []
        prev_sources: list[dict] = []
        if no:
            for pno in range(max(1, no - 5), no):
                cand = fpath.parent / f"ch{pno:04d}_draft.md"
                if cand.exists():
                    prev_texts.append((pno, cand.read_text(encoding="utf-8-sig")))
                    prev_sources.append({"no": pno, "source": f"候选目录:{cand.name}"})
                else:
                    earlier = db.one("SELECT title,text FROM chapter WHERE project_id=? AND no=?", (pid, pno))
                    if earlier and (earlier["text"] or "").strip():
                        prev_texts.append((pno, f"# 第{pno}章 {earlier['title']}\n\n{earlier['text']}"))
                        prev_sources.append({"no": pno, "source": "数据库收录正文"})
        rep = scorer.score_chapter(
            raw, chapter_no=no, outline=outline_dict, prev_texts=prev_texts,
            min_score=min_sc, slug=p["slug"], prev_sources=prev_sources,
        )
        print(scorer.format_score_report(rep, verbose=True))
        if args.review_result:
            editorial = review.validate(json.loads(Path(args.review_result).read_text(encoding="utf-8")), raw)
            for label, key in (("文风（高分更贴合）", "style"), ("AI味（高分更重）", "ai_tone")):
                part = editorial[key]
                print(f"  {label}：{part['score']}/10｜{part.get('reason', '')}｜{part.get('evidence', '')}")
        return 0 if rep["passed"] else 4

    # 批量评分（草稿目录或数据库章节）
    start_no = int(args.start or (args.chapter if args.chapter else 1))
    end_no = int(args.end or (args.chapter if args.chapter else 100))
    draft_dir = Path(args.dir) if args.dir else (Path("稿件") / p["slug"])

    reports = []
    history_cache: list[tuple[int, str]] = []
    history_sources: list[dict] = []
    for no in range(max(1, start_no - 5), end_no + 1):
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
        outline_dict = DB.jloads(ch["outline"], {}) if ch else {}
        f_cand = draft_dir / f"ch{no:04d}_draft.md"
        ext_cand = draft_dir / f"ch{no:04d}_extract.json"
        ext_data = None
        if ext_cand.exists():
            try:
                ext_data = json.loads(ext_cand.read_text(encoding="utf-8-sig"))
            except Exception:
                ext_data = None
        if f_cand.exists():
            raw = f_cand.read_text(encoding="utf-8-sig")
            cur_src = f"候选目录:{f_cand.name}"
        elif ch and (ch["text"] or "").strip():
            raw = f"# 第{no}章 {ch['title']}\n\n{ch['text']}"
            cur_src = "数据库收录正文"
        else:
            continue
        if no < start_no:
            history_cache.append((no, raw))
            history_sources.append({"no": no, "source": cur_src})
            continue
        v1_ref = ""
        if not args.dir:  # 评分当前正式草稿目录时自动开启防伪洗稿比对
            v1_ref = load_v1_reference(load_profile(p["slug"]), no)
        dead_rows = db.q(
            "SELECT name FROM character WHERE project_id=? AND status='dead' AND last_chapter>0 AND last_chapter<?",
            (pid, no),
        )
        dead_names = [r["name"] for r in dead_rows]
        rep = scorer.score_chapter(
            raw,
            slug=p["slug"],
            chapter_no=no,
            outline=outline_dict,
            prev_texts=history_cache[-5:],
            min_score=min_sc,
            v1_reference_text=v1_ref,
            extract_data=ext_data,
            require_four_checks=bool(getattr(args, "strict_4checks", False)),
            dead_characters=dead_names,
            prev_sources=history_sources[-5:],
        )
        history_cache.append((no, raw))
        history_sources.append({"no": no, "source": cur_src})
        reports.append(rep)
        if not args.fail_only or not rep["passed"]:
            print(scorer.format_score_report(rep, verbose=not args.summary_only))

    if not reports:
        print("未找到可评分的章节。")
        return 2

    passed_cnt = sum(1 for r in reports if r["passed"])
    avg_sc = sum(r["score"] for r in reports) / len(reports)
    total_cn = sum(r["cn_chars"] for r in reports)
    veto_cnt = sum(1 for r in reports if r["vetoes"])
    print("═" * 72)
    print(
        f"[汇总] 评分章节 {len(reports)} 章 ｜ 通过 {passed_cnt}/{len(reports)} 章（及格线 {min_sc}）｜ "
        f"均分 {avg_sc:.1f}/100 ｜ 红线拦截 {veto_cnt} 章 ｜ 纯汉字总计 {total_cn:,} 字"
    )
    return 0 if passed_cnt == len(reports) else 4


def cmd_apply(args) -> int:
    """把抽取结果 JSON 写进六类记忆表（与自动流程共用正文版本校验与证据门禁，动库前失败）。"""
    cfg, db, pid, p, _ = _ctx(args)
    path = Path(args.file)
    if not path.exists():
        print(f"找不到文件：{path}")
        return 2
    raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except Exception:
        from .textutil import extract_json
        try:
            data = extract_json(raw)
        except Exception as e:  # noqa: BLE001
            print(f"JSON 解析失败：{e}")
            return 1
    if isinstance(data, list):
        data = {"events": data}
    if not isinstance(data, dict):
        print("抽取结果必须是 JSON 对象。")
        return 2
    no = args.chapter
    if not no:
        pending = pending_extract_chapters(db, pid)
        no = pending[0] if pending else (next_chapter_no(db, pid) - 1)
    try:
        stats = apply_extraction_checked(
            db, pid, no, data,
            expected_hash=getattr(args, "expected_hash", "") or "",
            slug=p["slug"],
            check_gate=not getattr(args, "no_gate", False),
            commit=True,
        )
    except (ExtractionError, ConcurrencyError) as e:
        print(f"[抽取校验拦截] {e}")
        return 4
    try:
        agents.rollup_summaries(db, pid, no, None, cfg)
    except Exception as e:  # noqa: BLE001
        print(f"[摘要] 更新失败：{e}")
    print(f"第{no}章档案已入库：{stats}")
    return 0


def cmd_revise(args) -> int:
    """原子修订历史章节：在事务外校验正文与抽取，单事务切换正文与派生记忆，提交后再写文件副本。"""
    cfg, db, pid, p, _ = _ctx(args)
    text_path = Path(args.file)
    ext_path = Path(args.extract)
    if not text_path.exists():
        print(f"找不到正文文件：{text_path}")
        return 2
    if not ext_path.exists():
        print(f"找不到抽取文件：{ext_path}")
        return 2
    raw_text = text_path.read_text(encoding="utf-8-sig")
    raw_ext = ext_path.read_text(encoding="utf-8-sig")
    try:
        ext_data = json.loads(raw_ext)
    except Exception:
        from .textutil import extract_json
        try:
            ext_data = extract_json(raw_ext)
        except Exception as e:  # noqa: BLE001
            print(f"抽取 JSON 解析失败：{e}")
            return 1
    if isinstance(ext_data, list):
        ext_data = {"events": ext_data}
    if not isinstance(ext_data, dict):
        print("抽取文件必须是 JSON 对象。")
        return 2

    no = int(args.chapter)
    expected_hash = args.expected_hash if getattr(args, "expected_hash", None) else None
    try:
        res = revise_chapter_atomic(
            db, pid, no, raw_text, ext_data,
            title=args.title or "",
            expected_hash=expected_hash,
            slug=p["slug"],
            check_gate=not getattr(args, "no_gate", False),
            min_score=int(getattr(args, "min_score", 88) or 88),
            no_v1_check=bool(getattr(args, "no_v1_check", False)),
        )
    except (ExtractionError, ConcurrencyError) as e:
        print(f"[修订拦截] {e}")
        return 4

    # 数据库已提交，再同步生成文件副本（失败不回滚数据库，给出可重试命令）
    ch = db.one("SELECT title, text FROM chapter WHERE project_id=? AND no=?", (pid, no))
    file_err = ""
    if not getattr(args, "no_sync", False):
        try:
            save_chapter_file(cfg, no, res["title"], ch["text"] if ch else clean(raw_text), p["slug"])
        except OSError as e:
            file_err = str(e)
            print(f"[副本失败] 第{no}章数据库已提交，但写入副本文件失败：{e}")
            print(f"          可重试命令：python novel.py sync-files --chapter {no}")

    try:
        agents.rollup_summaries(db, pid, no, None, cfg)
    except Exception as e:  # noqa: BLE001
        print(f"[摘要] 更新失败：{e}")

    ver_tip = f"，旧版已存为 v{res['saved_version']}" if res.get("saved_version") else ""
    print(f"第{no}章原子修订完成（{res['word_count']}字，hash={res['text_hash']}{ver_tip}）：{res['stats']}")
    aff = res.get("affected") or {}
    if aff.get("downstream_chapters"):
        print(f"[受影响后续章节] {aff['downstream_chapters']}"
              + (f" ｜ 涉及人物：{aff['affected_characters']}" if aff.get("affected_characters") else "")
              + (f" ｜ 涉及伏笔：{aff['affected_foreshadows']}" if aff.get("affected_foreshadows") else ""))
        print(f"  如需按章重建后续派生记忆与摘要：python novel.py rebuild --from-chapter {aff['downstream_chapters'][0]}")
    if aff.get("stale_summaries"):
        print(f"[已标过期摘要] {', '.join(aff['stale_summaries'])}")
    return 0 if not file_err else 5


def cmd_sync_files(args) -> int:
    """把数据库中已提交的章节正文重新同步为 chapters/<slug>/ 副本文件。"""
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    if args.chapter:
        rows = db.q("SELECT no, title, text FROM chapter WHERE project_id=? AND no=? AND trim(text)<>''",
                    (pid, int(args.chapter)))
    else:
        rows = db.q("SELECT no, title, text FROM chapter WHERE project_id=? AND trim(text)<>'' ORDER BY no", (pid,))
    if not rows:
        print("没有可同步的已收录章节。")
        return 2
    synced = 0
    for r in rows:
        save_chapter_file(cfg, int(r["no"]), r["title"] or f"第{r['no']}章", r["text"], p["slug"])
        synced += 1
    print(f"已同步 {synced} 章正文副本。")
    return 0


def cmd_learn(args) -> int:
    """对已有正文重新抽取（换了模型/改了提示词/抽取失败恢复）。"""
    from .pipeline import _record_extract_failure
    cfg, db, pid, p, llm = _ctx(args, need_llm=True)
    if getattr(args, "pending", False):
        pnos = pending_extract_chapters(db, pid)
        rows = [db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, n)) for n in pnos]
        rows = [r for r in rows if r]
    elif getattr(args, "from_chapter", 0):
        rows = db.q("SELECT * FROM chapter WHERE project_id=? AND no>=? AND trim(text)<>'' ORDER BY no",
                    (pid, int(args.from_chapter)))
    else:
        rows = db.q("SELECT * FROM chapter WHERE project_id=? AND trim(text)<>'' ORDER BY no", (pid,))
        if args.chapter:
            rows = [r for r in rows if r["no"] == args.chapter]
    if not rows:
        print("没有可抽取的正文。")
        return 0
    failed = 0
    for r in rows:
        ch = db.one("SELECT * FROM chapter WHERE id=?", (r["id"],))
        cur_hash = chapter_text_hash(ch)
        outline_text = render_outline(DB.jloads(ch["outline"], {}))
        print(f"[抽取] 第{r['no']}章…")
        try:
            data = agents.extract(llm, db, pid, p, r["no"], outline_text, r["text"])
            stats = apply_extraction_checked(
                db, pid, r["no"], data,
                expected_hash=cur_hash,
                slug=p["slug"],
                check_gate=not getattr(args, "no_gate", False),
                commit=True,
            )
            agents.rollup_summaries(db, pid, r["no"], llm, cfg)
        except (LLMError, ExtractionError, ConcurrencyError, TimeoutError, ValueError, RuntimeError) as e:
            _record_extract_failure(db, pid, r["no"], e)
            print(f"  失败：{e}")
            failed += 1
            continue
        print(f"  完成：{stats}")
    return 1 if failed else 0


def cmd_seed(args) -> int:
    """导入开书设定（人物/世界观/伏笔/卷），不需要模型。"""
    cfg, db, pid, p, _ = _ctx(args)
    path = Path(args.file)
    if not path.exists():
        print(f"找不到文件：{path}")
        return 2
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"JSON 解析失败：{e}")
        return 1
    stats = seed_bible(db, pid, data)
    print(f"设定已入库：{stats}")
    print(f"提示：python novel.py status / char / world / fs 可逐项核对。")
    return 0


def cmd_volumes(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    rows = db.q("SELECT * FROM volume WHERE project_id=? ORDER BY no", (pid,))
    if not rows:
        print("还没有卷。用 `seed --file 设定.json` 导入卷纲。")
        return 0
    total = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0)
    print(f"《{p['title']}》共 {len(rows)} 卷，已完稿 {total} 章\n")
    for r in rows:
        done = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND volume_no=? AND text<>''",
                      (pid, r["no"]), 0)
        planned = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND volume_no=?", (pid, r["no"]), 0)
        print(f"第{r['no']:>2}卷 {r['title']}  第{r['from_ch']}-{r['to_ch']}章  "
              f"大纲{planned}章 / 完稿{done}章")
        if r["theme"]:
            print(f"      {truncate(r['theme'], 70)}")
    return 0


def cmd_pack(args) -> int:
    """导出成平台可逐章上传的文件夹。"""
    cfg, db, pid, p, _ = _ctx(args)
    with_title = not getattr(args, "no_title", False)
    root = report.pack(db, pid, cfg, with_title)
    n = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0)
    w = db.val("SELECT SUM(word_count) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0) or 0
    print(f"已导出发布包：{root}")
    print(f"  {n} 章 / {w:,} 字")
    print(f"  00_设定/        设定圣经、卷纲、文风")
    print(f"  第XX卷_卷名/    单章 txt（{'含首行章节标题' if with_title else '只有正文，标题在清单里'}）")
    print(f"  上传清单.csv    章号/标题/字数，按卷排序")
    mode = (cfg.get("platform", {}).get("delivery") or "serial").lower()
    print(f"  上传说明.md     {'完本交付检查与批次上传' if mode == 'complete' else '平台规则与日更节奏'}")
    if not n:
        print("\n[提醒] 还没有正文，这次只导出了设定。")
    return 0


def cmd_tone(args) -> int:
    """查看/设置文风与幽默度。"""
    cfg, db, pid, p, _ = _ctx(args)
    tone = DB.jloads(p["tone"] if "tone" in p.keys() else "", {})
    if args.file:
        path = Path(args.file)
        if not path.exists():
            print(f"找不到文件：{path}")
            return 2
        tone = json.loads(path.read_text(encoding="utf-8"))
        db.ex("UPDATE project SET tone=?, updated_at=? WHERE id=?",
              (json.dumps(tone, ensure_ascii=False), now(), pid))
        db.commit()
        print("文风配置已更新。下一章会生效（已写正文不会变）。")
    if args.humor is not None:
        tone["humor"] = max(0, min(5, args.humor))
        db.ex("UPDATE project SET tone=?, updated_at=? WHERE id=?",
              (json.dumps(tone, ensure_ascii=False), now(), pid))
        db.commit()
        print(f"幽默浓度已设为 {tone['humor']}/5。")
    from .prompts import render_tone
    print(render_tone(tone) or "（未配置文风）")


def cmd_rebuild(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    if getattr(args, "from_chapter", 0):
        res = rebuild_from_chapter(db, pid, int(args.from_chapter), cfg=cfg)
        print(f"已从第{args.from_chapter}章按章重建派生记忆（保留正文）：重建 {len(res['rebuilt'])} 章"
              + (f"，跳过无缓存抽取章 {res['skipped']}" if res["skipped"] else ""))
    n = reindex_all(db, pid)
    db.commit()
    cnt = db.val("SELECT COUNT(*) FROM chunk WHERE project_id=?", (pid,), 0)
    print(f"索引重建完成：{cnt} 个分块（覆盖 {n} 条记忆）。")
    return 0


def cmd_revert(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, args.chapter))
    if not ch:
        print("章节不存在。")
        return 0
    if not args.yes:
        print(f"将回滚第{args.chapter}章产生的：正文、摘要、人物状态、事件、新埋伏笔。")
        print("（人物档案的静态字段不会删除；正文会转为待写状态）")
        try:
            if input("确认？输入 yes: ").strip().lower() != "yes":
                print("已取消。")
                return 0
        except EOFError:
            print("已取消。")
            return 0
    stats = revert_chapter(db, pid, args.chapter)
    print(f"已回滚第{args.chapter}章：{stats}")
    aff = stats.get("affected") or {}
    if aff.get("stale_summaries"):
        print(f"[已标过期摘要] {', '.join(aff['stale_summaries'])}")
    if aff.get("downstream_chapters"):
        print(f"[受影响后续章节] {aff['downstream_chapters']}"
              + (f" ｜ 人物：{aff['affected_characters']}" if aff.get("affected_characters") else "")
              + (f" ｜ 伏笔：{aff['affected_foreshadows']}" if aff.get("affected_foreshadows") else ""))
        print(f"  重建后续派生记忆：python novel.py rebuild --from-chapter {aff['downstream_chapters'][0]}")
    print("现在可以 `python novel.py write --chapter %d --force` 重写，或用 `revise` 原子修订。" % args.chapter)
    return 0


def cmd_export(args) -> int:
    cfg, db, pid, p, _ = _ctx(args)
    fmt = (getattr(args, "format", "md") or "md").lower()
    if fmt == "md":
        path = report.export_markdown(db, pid, cfg, args.out or "")
        print(f"已导出 Markdown：{path}  （{word_count(path.read_text(encoding='utf-8')):,} 字）")
    else:
        from . import io_tools
        fn = {"txt": io_tools.export_txt, "epub": io_tools.export_epub, "docx": io_tools.export_docx}[fmt]
        path = fn(db, pid, cfg, args.out or "")
        print(f"已导出 {fmt.upper()}：{path}  （{path.stat().st_size:,} 字节）")
    if args.bible:
        bp = report.bible(db, pid, cfg)
        print(f"已导出设定圣经：{bp}")
    return 0


def cmd_import(args) -> int:
    """从 txt / md / docx 批量切章导入。默认预览，--yes 执行。"""
    from . import io_tools
    cfg, db, pid, p, _ = _ctx(args, readonly=not args.yes)
    raw = io_tools.read_source_text(args.file)
    chapters = io_tools.split_chapters(raw, start_no=args.start_from, renumber=args.renumber)
    if not chapters:
        print("未能从文件中切出有效章节。")
        return 2
    total_w = sum(c["words"] for c in chapters)
    print(f"识别到 {len(chapters)} 章（共 {total_w:,} 字）：")
    for c in chapters[:10]:
        print(f"  第{c['no']:04d}章 《{c['title']}》  {c['words']:,} 字")
    if len(chapters) > 10:
        print(f"  …… 其余 {len(chapters) - 10} 章（末章为第{chapters[-1]['no']}章《{chapters[-1]['title']}》）")
    if not args.yes:
        print("这是预览，没有写入数据库。确认后加 --yes 执行（覆盖已有章需另加 --force）。")
        return 0
    stats = io_tools.import_chapters(db, pid, cfg, p["slug"], chapters, force=args.force)
    print(f"导入完成：新增 {stats['imported']} 章，覆盖 {stats['overwritten']} 章，跳过 {stats['skipped']} 章。")
    return 0


def cmd_finish_check(args) -> int:
    from . import insight
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(insight.finish_check(db, pid))
    return 0


def cmd_schedule(args) -> int:
    from . import insight
    updating = any(x is not None for x in (args.daily, args.target, args.published))
    cfg, db, pid, p, _ = _ctx(args, readonly=not updating)
    if updating:
        insight.update_schedule(db, pid, daily_chapters=args.daily, target_chapters=args.target, published=args.published)
    print(insight.render_schedule(db, pid, cfg))
    return 0



# ---------------- 版本历史 / 批注清单 ----------------

def cmd_history(args) -> int:
    from . import revisions
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(revisions.render_history(db, pid, args.chapter))
    return 0


def cmd_diff(args) -> int:
    from . import revisions
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(revisions.diff_chapter(db, pid, args.chapter, args.v_from, args.v_to))
    return 0


def cmd_rollback(args) -> int:
    from . import revisions
    cfg, db, pid, p, _ = _ctx(args)
    target = revisions.get_version(db, pid, args.chapter, args.ver)
    if not target:
        print(f"第{args.chapter}章不存在版本 v{args.ver}。用 `python novel.py history --chapter {args.chapter}` 查看。")
        return 2
    print(f"将把第{args.chapter}章正文恢复为 v{args.ver}《{target['title'] or '无题'}》（{target['word_count']}字，{target['created_at']}）。")
    if not args.yes:
        print("这是预览，没有做任何修改。确认后加 --yes 执行（恢复前会自动把当前正文留存为新版本）。")
        return 0
    res = revisions.rollback_version(db, pid, args.chapter, args.ver)
    save_chapter_file(cfg, args.chapter, res["title"], target["text"] or "", p["slug"])
    extra = f"，原正文已留存为 v{res['saved_current_as']}" if res["saved_current_as"] else ""
    print(f"已恢复第{args.chapter}章至 v{args.ver}（{res['word_count']}字{extra}）。")
    return 0


def cmd_note(args) -> int:
    from . import revisions
    action = args.action
    cfg, db, pid, p, _ = _ctx(args, readonly=(action == "list"))
    if action == "add":
        nid = revisions.add_note(db, pid, args.text, chapter_no=args.chapter, kind=args.kind)
        print(f"已添加批注 #{nid}。")
    elif action == "list":
        print(revisions.render_notes(db, pid, chapter_no=args.chapter, include_done=args.all))
    elif action == "done":
        if not revisions.resolve_note(db, pid, args.id):
            print(f"找不到批注 #{args.id}。")
            return 2
        print(f"批注 #{args.id} 已标记完成。")
    elif action == "rm":
        if not revisions.delete_note(db, pid, args.id):
            print(f"找不到批注 #{args.id}。")
            return 2
        print(f"批注 #{args.id} 已删除。")
    return 0


# ---------------- 创作辅助与策划运营 ----------------

def cmd_graph(args) -> int:
    from . import craft
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    txt = craft.character_graph(db, pid)
    if args.out:
        Path(args.out).write_text(txt + "\n", encoding="utf-8")
        print(f"角色关系图已导出：{args.out}")
    else:
        print(txt)
    return 0


def cmd_pacing(args) -> int:
    from . import craft
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(craft.pacing_report(db, pid, args.start, args.end))
    return 0


def cmd_dedupe(args) -> int:
    from . import craft
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(craft.dedupe_report(db, pid, args.threshold))
    return 0


def cmd_lint(args) -> int:
    from . import craft
    if args.file:
        body = Path(args.file).read_text(encoding="utf-8-sig")
    elif args.chapter:
        cfg, db, pid, p, _ = _ctx(args, readonly=True)
        ch = db.one("SELECT text FROM chapter WHERE project_id=? AND no=?", (pid, args.chapter))
        if not ch or not (ch["text"] or "").strip():
            print(f"第{args.chapter}章没有正文。")
            return 2
        body = ch["text"]
    else:
        print("请指定 --chapter N 或 --file PATH。")
        return 2
    res = craft.lint_text(body)
    print(craft.render_lint(res))
    return 0


def _detect_inputs(args):
    from .detect import Chapter
    if (args.start is None) != (args.end is None):
        raise ValueError("区间检测请同时指定 --start 和 --end。")
    if args.file:
        source = Path(args.file)
        if source.suffix.lower() not in {".md", ".txt"}:
            raise ValueError("请提供 UTF-8 编码的 .txt 或 .md 正文。")
        return [Chapter(None, source.name, source.read_text(encoding="utf-8-sig"))]
    start = args.chapter if args.chapter is not None else args.start
    end = args.chapter if args.chapter is not None else args.end
    if not args.all and not (1 <= start <= end):
        raise ValueError("请使用正整数章号，且起始章不能大于结束章。")
    _, db, pid, _, _ = _ctx(args, readonly=True)
    try:
        sql = "SELECT no, title, text FROM chapter WHERE project_id=? AND trim(text)<>''"
        params = [pid]
        if not args.all:
            sql += " AND no BETWEEN ? AND ?"
            params.extend([start, end])
        rows = db.q(sql + " ORDER BY no", params)
    finally:
        db.close()
    if not args.all and len(rows) != end - start + 1:
        raise ValueError(f"第{start}–{end}章有缺章或空正文，请核对范围。")
    return [Chapter(r["no"], r["title"], r["text"]) for r in rows]


def cmd_detect(args) -> int:
    from . import detect, zhuque
    dest = Path(args.out) if args.out else None
    if dest:
        if dest.suffix.lower() not in {".md", ".json"}:
            raise ValueError("--out 需指定 .md 或 .json 文件。")
        if dest.exists():
            raise ValueError(f"报告路径已存在，请另取文件名，避免覆盖原稿或历史报告。{dest}")
    chapters = _detect_inputs(args)
    report = detect.analyze(chapters)
    if dest:
        dest.parent.mkdir(parents=True, exist_ok=True)
    failed = False
    if args.zhuque:
        try:
            if not os.getenv("MAKERS_MODELS_KEY") and sys.stdin.isatty():
                from getpass import getpass
                key = getpass("请输入腾讯 EdgeOne Makers API Key（本次使用，不保存） ")
            else:
                key = zhuque.require_key()
        except (zhuque.ZhuqueError, EOFError):
            print("未获取有效 MAKERS_MODELS_KEY，未上传正文。可去掉 --zhuque 进行本地检查。")
            return 3
        print(f"将逐章向腾讯朱雀提交所选正文（共 {len(chapters)} 份），消耗 Makers 额度。", flush=True)
        for i, (ch, row) in enumerate(zip(chapters, report["chapters"]), 1):
            try:
                row["zhuque"] = zhuque.classify(ch.body, key)
                print(f"朱雀已返回 {i}/{len(chapters)}", flush=True)
            except zhuque.ZhuqueError as exc:
                row["error"] = str(exc)
                print(f"第 {i} 份检测失败，已停止后续请求。{exc}")
                failed = True
                break
    if getattr(args, "compare", None):
        prev_path = Path(args.compare)
        if not prev_path.exists():
            raise ValueError(f"找不到用于对比的历史检测 JSON：{prev_path}")
        prev_report = json.loads(prev_path.read_text(encoding="utf-8-sig"))
        report["comparison"] = detect.compare_reports(prev_report, report)
    if getattr(args, "review_json", None):
        rev_path = Path(args.review_json)
        if not rev_path.exists():
            raise ValueError(f"找不到编辑审读 JSON：{rev_path}")
        raw_rev = json.loads(rev_path.read_text(encoding="utf-8-sig"))
        if isinstance(raw_rev, dict) and ("four_questions" in raw_rev or "reader_questions" in raw_rev):
            key = str(raw_rev.get("chapter_no") or (chapters[0].no if len(chapters) == 1 and chapters[0].no is not None else "file"))
            report["editorial_reviews"] = {key: raw_rev}
        elif isinstance(raw_rev, dict):
            report["editorial_reviews"] = {str(k): v for k, v in raw_rev.items()}
        else:
            raise ValueError("编辑审读 JSON 必须是单章结果对象或按章号映射的对象。")
    if dest:
        result = (json.dumps(report, ensure_ascii=False, indent=2) + "\n"
                  if dest.suffix.lower() == ".json" else detect.render(report))
        with dest.open("x", encoding="utf-8") as f:
            f.write(result)
        print(f"已写入检测报告 {dest}")
    else:
        print(detect.render(report))
    return 3 if failed else 0


def cmd_style_learn(args) -> int:
    from . import craft
    texts = [Path(f).read_text(encoding="utf-8-sig") for f in args.files]
    slug = ""
    if not args.no_save:
        cfg, db, pid, p, _ = _ctx(args, readonly=True)
        slug = p["slug"]
    prof = craft.learn_style(texts, slug=slug, save=not args.no_save)
    print("文风样本指纹：")
    for g in prof["guidelines"]:
        print(f"  · {g}")
    if prof.get("saved_to"):
        print(f"已保存：{prof['saved_to']}（后续 brief / 写作包会自动引用）")
    return 0


def cmd_titles(args) -> int:
    from . import craft
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    print(craft.analyze_titles(db, pid))
    return 0


def cmd_blueprint(args) -> int:
    from . import craft
    cfg, db, pid, p, _ = _ctx(args, readonly=True)
    out = craft.generate_blueprint(p, cfg)
    print(f"立项策划案模板就绪：{out}")
    return 0


def cmd_spinoff(args) -> int:
    from . import craft
    cfg, db, pid, p, _ = _ctx(args)
    res = craft.create_spinoff(db, pid, args.slug, args.title, genre=args.genre)
    print(f"已创建番外/续作项目 `{res['slug']}`《{args.title}》（复制世界观 {res['world_entries']} 条、人物 {res['characters']} 人）。")
    print(f"切换项目：python novel.py use {res['slug']}")
    return 0

# ---------------- 备份 / 恢复 / 清理 ----------------

def _db_and_cfg():
    cfg = load_config()
    return cfg, path_of(cfg, "db")


def cmd_backup(args) -> int:
    from . import safety
    cfg, dbp = _db_and_cfg()
    out = safety.create_snapshot(dbp, CONFIG_PATH, args.label or "manual", root=ROOT)
    print(f"快照已创建：{out}（{safety.human_size(out.stat().st_size)}）")
    return 0


def cmd_snapshots(args) -> int:
    from . import safety
    snaps = safety.list_snapshots(ROOT)
    if not snaps:
        print("还没有快照。用 `python novel.py backup` 创建。")
        return 0
    for s in snaps:
        info = safety.snapshot_info(s)
        print(f"  {info['file']}  {safety.human_size(info['size'])}  {info['files']} 个文件  {'含数据库' if info['has_db'] else '无数据库'}")
    return 0


def cmd_restore(args) -> int:
    from . import safety
    cfg, dbp = _db_and_cfg()
    zpath = safety.resolve_snapshot(args.snapshot, ROOT)
    info = safety.snapshot_info(zpath)
    print(f"将从快照恢复：{info['file']}（{info['files']} 个文件，{'含数据库' if info['has_db'] else '无数据库'}）")
    print("这会覆盖当前的数据库与 设定/稿件/chapters/exports/文库。恢复前会先自动做一次快照。")
    if not args.yes:
        print("这是预览，没有做任何修改。确认后加 --yes 执行。")
        return 0
    pre = safety.create_snapshot(dbp, CONFIG_PATH, "before_restore", root=ROOT)
    print(f"已创建恢复前快照：{pre.name}")
    done = safety.restore_snapshot(zpath, dbp, CONFIG_PATH, root=ROOT, restore_config=args.with_config)
    print("已恢复：" + "、".join(done))
    return 0


def cmd_clean(args) -> int:
    """清理某个项目（数据库记录 + 设定/稿件/文库/导出）。默认只预览。"""
    from . import safety
    cfg, dbp = _db_and_cfg()
    slug = args.slug or active_slug(cfg, getattr(args, "project", "") or "")
    if not slug:
        print("请用 --slug 指定要清理的项目（`python novel.py projects` 可查看）。")
        return 2
    plan = safety.plan_clean_project(dbp, slug, ROOT, with_files=not args.db_only,
                                     with_chapters_dir=args.chapters_dir)
    if not plan.get("pid") and not plan["paths"]:
        print(f"项目 `{slug}` 没有可清理的内容。")
        return 0
    print(f"清理项目 `{slug}`" + (f"《{plan['title']}》" if plan.get("title") else "") + " 将影响：")
    for t, n in plan["rows"].items():
        print(f"  数据库 {t}：{n} 行")
    for pth in plan["paths"]:
        print(f"  文件 {pth}")
    if not args.yes:
        print("这是预览，没有做任何修改。确认后加 --yes 执行（执行前会自动做快照，可用 restore 撤销）。")
        return 0
    pre = safety.create_snapshot(dbp, CONFIG_PATH, f"before_clean_{slug}", root=ROOT)
    print(f"已创建清理前快照：{pre.name}")
    safety.apply_clean_project(dbp, plan)
    print("清理完成。")
    return 0


def cmd_doctor(args) -> int:
    print(BANNER)
    ok = True
    print(f"  Python      {sys.version.split()[0]}")
    try:
        import sqlite3
        print(f"  SQLite      {sqlite3.sqlite_version}")
        c = sqlite3.connect(":memory:")
        c.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
        print("  FTS5        可用")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"  FTS5        不可用：{e}")
    cfg = load_config()
    print(f"  配置        {CONFIG_PATH}")
    print(f"  接口        {cfg['llm']['base_url']}  模型 {cfg['llm']['model']}")
    key = cfg["llm"].get("api_key")
    print(f"  API Key     {'已配置（' + str(len(key)) + ' 位）' if key else '未配置（可用 --provider mock 离线演示）'}")
    dbp = path_of(cfg, "db")
    print(f"  数据库      {dbp}  {'存在' if dbp.exists() else '尚未创建'}")
    if dbp.exists():
        db = DB(dbp)
        print(f"  库版本      v{db.user_version}（当前代码 v{CURRENT_DB_VERSION}）")
        for r in db.projects():
            done = db.val("SELECT COUNT(*) FROM chapter WHERE project_id=? AND text<>''", (r["id"],), 0)
            print(f"    项目 {r['slug']}：《{r['title']}》 {done} 章")
    ready = False
    try:
        llm = build_llm(cfg)
        print(f"  引擎        {llm.name}")
        ready = not isinstance(llm.name, str) or "mock" not in llm.name
    except LLMError as e:
        print(f"  引擎        未就绪：{e}")
    if not ok:
        print("\n  自检结论：有阻塞项（检索能力不可用），请先修复")
    elif ready:
        print("\n  自检结论：可正式创作")
    else:
        print("\n  自检结论：结构可用，仅能离线演示。设置 NOVEL_API_KEY 后即可正式创作")
    return 0 if ok else 1


# ---------------- 参数 ----------------

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="novel.py", description="全自动长篇小说创作台",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="""常用：
  python novel.py new --title "长夜灯" --genre 悬疑 --idea idea.md
  python novel.py plan --chapters 12
  python novel.py auto --to 6
  python novel.py status / search 青铜灯 / timeline / fs --open
""")
    ap.add_argument("-p", "--project", default="", help="项目 slug")
    ap.add_argument("--db", default="", help="数据库路径（默认 data/novel.db）")
    ap.add_argument("--provider", default="", help="openai | mock")
    ap.add_argument("--model", default="", help="覆盖模型名")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup", help="配置模型接口")
    s.add_argument("--base-url", default="")
    s.add_argument("--model", default="")
    s.add_argument("--key", default="")
    s.set_defaults(func=cmd_setup)

    s = sub.add_parser("new", help="创建作品")
    s.add_argument("--title", required=True)
    s.add_argument("--slug", default="")
    s.add_argument("--genre", default="")
    s.add_argument("--premise", default="")
    s.add_argument("--idea", default="", help="设定/点子文本文件")
    s.add_argument("--style", default="")
    s.add_argument("--tone", default="", help="文风 JSON 文件（幽默度/梗/禁区）")
    s.add_argument("--platform", default="fanqie", help="fanqie | qidian | other")
    s.add_argument("--pov", default="第三人称限知")
    s.add_argument("--words", type=int, default=3000)
    s.set_defaults(func=cmd_new)

    s = sub.add_parser("use", help="切换项目")
    s.add_argument("slug")
    s.set_defaults(func=cmd_use)

    s = sub.add_parser("projects", help="列出项目")
    s.set_defaults(func=cmd_projects)

    s = sub.add_parser("status", help="进度总览")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("plan", help="生成卷章大纲")
    s.add_argument("--chapters", type=int, default=12)
    s.add_argument("--start", type=int, default=0)
    s.set_defaults(func=cmd_plan)

    s = sub.add_parser("write", help="写单章或多章")
    s.add_argument("--chapters", type=int, default=1)
    s.add_argument("--chapter", type=int, default=0)
    s.add_argument("--start", type=int, default=0)
    s.add_argument("--force", action="store_true", help="已有正文也重写")
    s.add_argument("--no-stream", action="store_true")
    s.add_argument("--plan-ahead", type=int, default=5, help="缺大纲时自动补几章")
    s.add_argument("--stop-on-flag", action="store_true", help="出现一致性问题就停")
    s.add_argument("--context-chars", type=int, default=0)
    s.set_defaults(func=cmd_write)

    s = sub.add_parser("auto", help="全自动连载（写到第 N 章）")
    s.add_argument("--to", type=int, default=0, help="写到第几章")
    s.add_argument("--chapters", type=int, default=1)
    s.add_argument("--force", action="store_true")
    s.add_argument("--no-stream", action="store_true")
    s.add_argument("--plan-ahead", type=int, default=5)
    s.add_argument("--stop-on-flag", action="store_true")
    s.add_argument("--context-chars", type=int, default=0)
    s.set_defaults(func=cmd_auto)

    s = sub.add_parser("brief", help="预览某章的写作包")
    s.add_argument("--chapter", type=int, default=0)
    s.set_defaults(func=cmd_brief)

    s = sub.add_parser("search", help="检索历史剧情")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=8)
    s.add_argument("--before", type=int, default=0, help="只看第 N 章之前")
    s.set_defaults(func=cmd_search)

    s = sub.add_parser("ask", help="基于记忆库问答")
    s.add_argument("query")
    s.set_defaults(func=cmd_ask)

    s = sub.add_parser("char", help="人物档案")
    s.add_argument("--name", default="")
    s.add_argument("--limit", type=int, default=30)
    s.set_defaults(func=cmd_char)

    s = sub.add_parser("timeline", help="剧情时间线")
    s.add_argument("--start", type=int, default=1)
    s.add_argument("--end", type=int, default=9999)
    s.add_argument("--limit", type=int, default=200)
    s.set_defaults(func=cmd_timeline)

    s = sub.add_parser("fs", help="伏笔台账")
    s.add_argument("--open", action="store_true", help="只看未回收")
    s.add_argument("--health", action="store_true", help="只看超期未收 / 长期搁置的伏笔")
    s.add_argument("--dormant", type=int, default=20, help="多少章没推进算“搁置”（配合 --health）")
    s.set_defaults(func=cmd_fs)

    s = sub.add_parser("recap", help="前情提要：现在是什么局面（人物状态/伏笔/数值/问题）")
    s.add_argument("--at", type=int, default=0, help="截至第几章，缺省为已写到的最后一章")
    s.add_argument("--recent", type=int, default=5, help="展示最近几章摘要")
    s.add_argument("--dormant", type=int, default=20, help="伏笔搁置判定章数")
    s.set_defaults(func=cmd_recap)

    s = sub.add_parser("ledger", help="数值台账（境界/金钱/年龄等逐章变化）")
    s.add_argument("--subject", default="")
    s.add_argument("--name", default="")
    s.set_defaults(func=cmd_ledger)

    s = sub.add_parser("world", help="世界观条目")
    s.add_argument("--category", default="")
    s.set_defaults(func=cmd_world)

    s = sub.add_parser("summary", help="分层摘要")
    s.add_argument("--level", default="all", choices=["all", "global", "arc", "plan"])
    s.set_defaults(func=cmd_summary)

    s = sub.add_parser("flags", help="一致性问题")
    s.add_argument("--all", action="store_true")
    s.add_argument("--resolve", type=int, default=0)
    s.set_defaults(func=cmd_flags)

    s = sub.add_parser("seed", help="导入开书设定（人物/世界观/伏笔/卷）")
    s.add_argument("--file", required=True)
    s.set_defaults(func=cmd_seed)

    s = sub.add_parser("volumes", help="卷与进度")
    s.set_defaults(func=cmd_volumes)

    s = sub.add_parser("pack", help="导出平台上传包（分卷目录+单章txt+清单）")
    s.add_argument("--with-title", action="store_true", default=True, help="txt 首行带上章节标题（默认开启）")
    s.add_argument("--no-title", action="store_true", help="txt 不带章节标题，仅留纯正文")
    s.set_defaults(func=cmd_pack)

    s = sub.add_parser("tone", help="查看/设置文风与幽默度")
    s.add_argument("--file", default="")
    s.add_argument("--humor", type=int, default=None, help="幽默浓度 0-5")
    s.set_defaults(func=cmd_tone)

    s = sub.add_parser("outline", help="导入大纲 JSON（无需模型）")
    s.add_argument("--file", required=True)
    s.add_argument("--start", type=int, default=0)
    s.set_defaults(func=cmd_outline)

    s = sub.add_parser("prompt", help="导出提示词供外部模型执行（无需 API Key）")
    s.add_argument("--chapter", type=int, default=0)
    s.add_argument("--task", default="write", choices=["plan", "write", "critique", "extract", "review"])
    s.add_argument("--count", type=int, default=5, help="plan 时要几章")
    s.add_argument("--out", default="")
    s.add_argument("--file", default="", help="review 时的待审正文文件")
    s.add_argument("--draft-dir", default="", help="review 时优先读取相邻改稿的候选目录")
    s.set_defaults(func=cmd_prompt)

    s = sub.add_parser("review", help="审阅章节（支持编辑/读者双视角，可导出提示词或校验结果 JSON）")
    s.add_argument("--chapter", type=int, required=True)
    s.add_argument("--file", default="")
    s.add_argument("--draft-dir", default="", help="候选改稿目录（存在前章草稿时优先读取并标明来源）")
    s.add_argument("--mode", choices=["editor", "reader"], default="editor", help="editor=编辑一致性四问 | reader=追读读者体验")
    s.add_argument("--prompt-out", default="", help="导出审阅提示词到文件（无需 API Key）")
    s.add_argument("--out", default="")
    s.add_argument("--result", default="", help="校验外部模型产出的审阅结果 JSON（不调模型）")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("ingest", help="收录外部写好的正文（自带质量评分门禁，低于及格线自动拦截）")
    s.add_argument("--chapter", type=int, default=0)
    s.add_argument("--file", required=True)
    s.add_argument("--title", default="")
    s.add_argument("--force", action="store_true")
    s.add_argument("--min-score", type=int, default=88, help="最低准入分数（默认 88）")
    s.add_argument("--no-gate", action="store_true", help="跳过评分门禁（仅调试用）")
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser("score", help="运行签约级 100 分制质量门禁评分")
    s.add_argument("--chapter", type=int, default=0)
    s.add_argument("--start", type=int, default=0)
    s.add_argument("--end", type=int, default=0)
    s.add_argument("--file", default="", help="指定单个草稿文件评分")
    s.add_argument("--dir", default="", help="指定草稿目录批量评分")
    s.add_argument("--min-score", type=int, default=88, help="及格分数线（默认 88）")
    s.add_argument("--fail-only", action="store_true", help="仅打印未通过章节")
    s.add_argument("--summary-only", action="store_true", help="仅打印每章总分与汇总")
    s.add_argument("--strict-4checks", action="store_true", help="强制校验 extract.json 四大必查逐字引文证据")
    s.add_argument("--review-result", default="", help="与 --file 一起显示已核验的文风和AI味分项")
    s.set_defaults(func=cmd_score)

    s = sub.add_parser("apply", help="写入抽取结果 JSON（统一正文版本与证据门禁，动库前拦截）")
    s.add_argument("--chapter", type=int, default=0)
    s.add_argument("--file", required=True)
    s.add_argument("--expected-hash", default="", help="可选：期望匹配的当前正文哈希（防并发覆盖）")
    s.add_argument("--no-gate", action="store_true", help="跳过四大必查证据门禁（仅调试用）")
    s.set_defaults(func=cmd_apply)

    s = sub.add_parser("revise", help="原子修订章节：单事务切换正文与派生记忆，提交后再同步副本")
    s.add_argument("--chapter", type=int, required=True)
    s.add_argument("--file", required=True, help="候选正文 Markdown/TXT 文件")
    s.add_argument("--extract", required=True, help="对应的抽取结果 JSON 文件")
    s.add_argument("--title", default="")
    s.add_argument("--expected-hash", default=None, help="可选：提交前核验的旧正文哈希")
    s.add_argument("--min-score", type=int, default=88)
    s.add_argument("--no-gate", action="store_true", help="跳过质量评分与证据门禁")
    s.add_argument("--no-v1-check", action="store_true", help="跳过旧稿比对")
    s.add_argument("--no-sync", action="store_true", help="仅提交数据库，不写入 chapters/ 目录副本（适合临时库演练）")
    s.set_defaults(func=cmd_revise)

    s = sub.add_parser("sync-files", help="把数据库中已提交的正文重新同步为 chapters/ 文件副本")
    s.add_argument("--chapter", type=int, default=0, help="只同步指定章号（缺省同步全部）")
    s.set_defaults(func=cmd_sync_files)

    s = sub.add_parser("learn", help="重新抽取档案（支持 --pending 仅恢复失败/待抽取章）")
    s.add_argument("--chapter", type=int, default=0)
    s.add_argument("--pending", action="store_true", help="只对抽取未完成/失败的章节恢复抽取")
    s.add_argument("--from-chapter", type=int, default=0, help="从第 N 章起按章重抽（保留正文）")
    s.add_argument("--no-gate", action="store_true", help="跳过四大必查证据门禁")
    s.set_defaults(func=cmd_learn)

    s = sub.add_parser("rebuild", help="重建检索索引（加 --from-chapter N 可按章重建后续派生记忆与摘要）")
    s.add_argument("--from-chapter", type=int, default=0, help="从第 N 章起按章重建派生记忆（保留原文）")
    s.set_defaults(func=cmd_rebuild)

    s = sub.add_parser("revert", help="回滚某章派生记忆")
    s.add_argument("--chapter", type=int, required=True)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_revert)

    s = sub.add_parser("export", help="导出正文/设定（支持 md / txt / epub / docx）")
    s.add_argument("--format", choices=["md", "txt", "epub", "docx"], default="md", help="导出格式，默认 md")
    s.add_argument("--out", default="")
    s.add_argument("--bible", action="store_true")
    s.set_defaults(func=cmd_export)

    s = sub.add_parser("import", help="从 txt / md / docx 批量切章导入（默认预览，--yes 才写入）")
    s.add_argument("--file", required=True, help="源文件路径（.txt / .md / .docx）")
    s.add_argument("--start-from", type=int, default=1, help="无章号或重排时的起始章号")
    s.add_argument("--renumber", action="store_true", help="忽略原章号，从 --start-from 顺序重排")
    s.add_argument("--force", action="store_true", help="覆盖已有正文（原正文自动留存历史版）")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_import)

    s = sub.add_parser("finish-check", help="完本检查（断号/伏笔回收率/核心人物交代/遗留问题）")
    s.set_defaults(func=cmd_finish_check)

    s = sub.add_parser("schedule", help="更新计划与存稿预警看板")
    s.add_argument("--daily", type=float, default=None, help="设置日更章数（如 2）")
    s.add_argument("--target", type=int, default=None, help="设置完本目标总章数")
    s.add_argument("--published", type=int, default=None, help="设置当前已发布到第几章")
    s.set_defaults(func=cmd_schedule)

    s = sub.add_parser("history", help="查看某章的历史版本")
    s.add_argument("--chapter", type=int, required=True)
    s.set_defaults(func=cmd_history)

    s = sub.add_parser("diff", help="对比章节的两个版本（默认最新历史版 vs 当前正文）")
    s.add_argument("--chapter", type=int, required=True)
    s.add_argument("--from", dest="v_from", type=int, default=0, help="源版本号，缺省为最新历史版")
    s.add_argument("--to", dest="v_to", type=int, default=0, help="目标版本号，0 表示当前正文")
    s.set_defaults(func=cmd_diff)

    s = sub.add_parser("rollback", help="把某章正文恢复到指定历史版本（默认预览，--yes 才执行）")
    s.add_argument("--chapter", type=int, required=True)
    s.add_argument("--ver", type=int, required=True)
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_rollback)

    s = sub.add_parser("note", help="章节批注清单（待改/存疑/润色/伏笔/灵感）")
    nsub = s.add_subparsers(dest="action", required=True)
    na = nsub.add_parser("add", help="添加批注")
    na.add_argument("--chapter", type=int, default=0, help="章号，0 表示全书级")
    na.add_argument("--kind", choices=["todo", "doubt", "polish", "foreshadow", "idea", "feedback"], default="todo")
    na.add_argument("--text", required=True, help="批注内容")
    na.set_defaults(func=cmd_note)
    nl = nsub.add_parser("list", help="列出批注")
    nl.add_argument("--chapter", type=int, default=0)
    nl.add_argument("--all", action="store_true", help="包含已完成")
    nl.set_defaults(func=cmd_note)
    nd = nsub.add_parser("done", help="标记批注完成")
    nd.add_argument("id", type=int)
    nd.set_defaults(func=cmd_note)
    nr = nsub.add_parser("rm", help="删除批注")
    nr.add_argument("id", type=int)
    nr.set_defaults(func=cmd_note)


    s = sub.add_parser("graph", help="角色关系 Mermaid 图 + 人物弧光 + 对手戏同场统计")
    s.add_argument("--out", default="", help="导出到指定 Markdown 文件")
    s.set_defaults(func=cmd_graph)

    s = sub.add_parser("pacing", help="情绪与张力节奏曲线 + 连续平淡/过载预警")
    s.add_argument("--start", type=int, default=1)
    s.add_argument("--end", type=int, default=9999)
    s.set_defaults(func=cmd_pacing)

    s = sub.add_parser("dedupe", help="全书跨章重复度扫描（相似开头/章末/正文桥段）")
    s.add_argument("--threshold", type=float, default=0.22, help="相似度阈值，默认 0.22")
    s.set_defaults(func=cmd_dedupe)

    s = sub.add_parser("lint", help="独立去 AI 味诊断（按行号定位 AI 腔/套话/旁白并给改法）")
    s.add_argument("--chapter", type=int, default=0)
    s.add_argument("--file", default="")
    s.set_defaults(func=cmd_lint)

    s = sub.add_parser("detect", help="本地查重复措辞与引文字数，可选腾讯朱雀检测",
                       description="默认离线，章节取自当前项目收录正文。仅 --zhuque 会向腾讯提交正文并消耗额度。",
                       allow_abbrev=False)
    source = s.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", help="独立 UTF-8 文稿（.txt / .md），按一份处理")
    source.add_argument("--chapter", type=int, help="单章章号")
    source.add_argument("--start", type=int, help="起始章号，与 --end 合用")
    source.add_argument("--all", action="store_true", help="所有已收录的非空正文")
    s.add_argument("--end", type=int, help="结束章号，含本章")
    s.add_argument("--zhuque", action="store_true",
                   help="逐章上传正文给腾讯朱雀，使用 MAKERS_MODELS_KEY 或终端临时输入密钥")
    s.add_argument("--compare", default="", help="与历史检测 JSON 对比改稿前后正文版本及三项占比")
    s.add_argument("--review-json", default="", help="附加编辑审读 JSON，在报告中与朱雀结果并排展示")
    s.add_argument("--out", help="新建 Markdown 报告或完整 JSON（.md / .json），省略则打印")
    s.set_defaults(func=cmd_detect)

    s = sub.add_parser("style-learn", help="从参考样本文本提取量化文风指纹")
    s.add_argument("files", nargs="+", help="一个或多个参考文本文件（.txt / .md）")
    s.add_argument("--no-save", action="store_true", help="只打印不写入 设定/<slug>/style_profile.json")
    s.set_defaults(func=cmd_style_learn)

    s = sub.add_parser("titles", help="章节标题体检（重名/长度异常/高频词）")
    s.set_defaults(func=cmd_titles)

    s = sub.add_parser("blueprint", help="在 设定/<slug>/00_立项策划.md 生成立项策划案模板")
    s.set_defaults(func=cmd_blueprint)

    s = sub.add_parser("spinoff", help="番外/续作建书（复用当前项目世界观与人物静态档案）")
    s.add_argument("--slug", required=True, help="新项目 slug")
    s.add_argument("--title", required=True, help="新书名")
    s.add_argument("--genre", default="", help="题材，缺省沿用主书")
    s.set_defaults(func=cmd_spinoff)

    s = sub.add_parser("backup", help="创建快照（数据库+设定+稿件+导出）")
    s.add_argument("--label", default="manual", help="快照名称标签")
    s.set_defaults(func=cmd_backup)

    s = sub.add_parser("snapshots", help="列出快照")
    s.set_defaults(func=cmd_snapshots)

    s = sub.add_parser("restore", help="从快照恢复（默认预览，--yes 才执行）")
    s.add_argument("snapshot", nargs="?", default="latest", help="快照文件名/路径，默认 latest")
    s.add_argument("--yes", action="store_true")
    s.add_argument("--with-config", action="store_true", help="同时恢复 config.json")
    s.set_defaults(func=cmd_restore)

    s = sub.add_parser("clean", help="清理某个项目的内容（默认预览，--yes 才执行）")
    s.add_argument("--slug", default="", help="要清理的项目 slug，缺省为当前项目")
    s.add_argument("--db-only", action="store_true", help="只清数据库记录，保留文件")
    s.add_argument("--chapters-dir", action="store_true", help="同时清空 chapters/ 目录")
    s.add_argument("--yes", action="store_true")
    s.set_defaults(func=cmd_clean)

    s = sub.add_parser("doctor", help="环境自检")
    s.set_defaults(func=cmd_doctor)

    return ap


GLOBAL_OPTS = {"-p", "--project", "--db", "--provider", "--model"}


def _hoist(argv: list[str]) -> list[str]:
    """允许把全局参数写在子命令之后（python novel.py auto --to 3 --provider mock）。"""
    head: list[str] = []
    rest: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        key = a.split("=", 1)[0]
        if key in GLOBAL_OPTS:
            if "=" in a:
                head.append(a)
            elif i + 1 < len(argv):
                head.append(a)
                head.append(argv[i + 1])
                i += 1
            else:
                head.append(a)
        else:
            rest.append(a)
        i += 1
    return head + rest


def main(argv=None) -> int:
    ap = build_parser()
    raw = list(sys.argv[1:] if argv is None else argv)
    args = ap.parse_args(_hoist(raw))
    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        print("\n已中断。")
        return 130
    except LLMError as e:
        print(f"[模型错误] {e}")
        return 3
    except (OSError, ValueError) as e:
        print(f"[输入错误] {e}")
        return 2
    except PipelineError as e:
        print(f"[流程错误] {e}")
        return 1
    finally:
        while _OPEN_DBS:
            try:
                _OPEN_DBS.pop().close()
            except Exception:
                pass
