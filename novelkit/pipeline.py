"""全自动流水线：开写 → 审稿 → 修订 → 抽取 → 入库 → 滚动摘要 → 落盘。"""
from __future__ import annotations

import json
from pathlib import Path

from . import agents
from .config import path_of
from .context import build_context, critic_context, render_outline
from .db import DB, now
from .knowledge import (
    ConcurrencyError,
    ExtractionError,
    apply_extraction_checked,
    chapter_text_hash,
    pending_extract_chapters,
    save_chapter_text,
)
from .llm import BaseLLM, BudgetError, LLMError
from .textutil import truncate, word_count


class PipelineError(RuntimeError):
    pass


def _rule(ch: str = "─", n: int = 64) -> None:
    print(ch * n, flush=True)


def next_chapter_no(db: DB, pid: int) -> int:
    """下一章该写哪一章：若有已有正文但抽取未完成的章节，优先返回它以恢复抽取；否则接大纲。"""
    pending = pending_extract_chapters(db, pid)
    if pending:
        return int(pending[0])
    last_written = db.val("SELECT MAX(no) FROM chapter WHERE project_id=? AND text<>''", (pid,), 0) or 0
    planned = db.val("SELECT MIN(no) FROM chapter WHERE project_id=? AND no>? AND status='planned'",
                     (pid, last_written), None)
    if planned:
        return int(planned)
    last = db.val("SELECT MAX(no) FROM chapter WHERE project_id=?", (pid,), 0) or 0
    return int(last) + 1


def ensure_outline(db: DB, pid: int, project, cfg: dict, llm: BaseLLM, no: int,
                   auto_plan: int = 5) -> dict:
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if ch and (ch["outline"] or "") not in ("", "{}", "null"):
        return ch
    print(f"[规划] 第{no}章缺少大纲，生成 {auto_plan} 章大纲…", flush=True)
    agents.generate_outline(db, pid, llm, project, auto_plan, start_no=no)
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if not ch:
        raise PipelineError(f"无法为第{no}章生成大纲")
    return ch


def save_chapter_file(cfg: dict, no: int, title: str, text: str, slug: str = "") -> Path | None:
    if not cfg.get("writing", {}).get("save_chapter_files", True):
        return None
    d = path_of(cfg, "chapters")
    if slug:  # 按项目分子目录，避免多本书的章节副本互相覆盖
        d = d / slug
    d.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in (title or "") if c not in r'\/:*?"<>|').strip() or "未命名"
    p = d / f"ch{no:04d}_{safe}.md"
    p.write_text(f"# 第{no}章 {title}\n\n{text}\n", encoding="utf-8")
    return p


def _record_extract_failure(db: DB, pid: int, no: int, err: Exception) -> None:
    msg = str(err)[:300]
    with db.transaction():
        dup = db.one(
            "SELECT id FROM flag WHERE project_id=? AND chapter_no=? AND kind='抽取失败' AND resolved=0 LIMIT 1",
            (pid, no),
        )
        fix_cmd = f"运行 `python novel.py learn --chapter {no}` 恢复抽取（或重跑 write/auto，不会重新生成正文）"
        if dup:
            db.ex("UPDATE flag SET message=?, fix=?, created_at=? WHERE id=?", (msg, fix_cmd, now(), dup["id"]))
        else:
            db.ex(
                """INSERT INTO flag(project_id,chapter_no,severity,kind,message,evidence,fix,resolved,created_at)
                   VALUES(?,?,'high','抽取失败',?,?,?,0,?)""",
                (pid, no, msg, "", fix_cmd, now()),
            )
        ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
        if ch and "extract_status" in ch.keys():
            db.ex(
                "UPDATE chapter SET extract_status='failed', extract_error=?, updated_at=? WHERE id=?",
                (msg, now(), ch["id"]),
            )


def _run_extract_for_saved(
    db: DB, pid: int, project, cfg: dict, llm: BaseLLM, no: int,
    outline_text: str, text: str, expected_hash: str,
) -> tuple[dict, str]:
    """对已保存正文执行统一抽取与校验入库；返回 (stats, error_msg)。"""
    print("[记忆] 抽取人物/事件/伏笔/状态…", flush=True)
    try:
        data = agents.extract(llm, db, pid, project, no, outline_text, text)
        stats = apply_extraction_checked(
            db, pid, no, data,
            expected_hash=expected_hash,
            slug=project["slug"],
            check_gate=True,
            commit=True,
        )
    except BudgetError as e:
        print(f"[预算暂停] 第{no}章正文已保存，记忆抽取待恢复：{e}", flush=True)
        return {}, str(e)
    except (LLMError, ExtractionError, ConcurrencyError, TimeoutError, ValueError, RuntimeError) as e:
        _record_extract_failure(db, pid, no, e)
        print(f"[抽取失败] 第{no}章正文已保存，但记忆抽取未完成：{e}", flush=True)
        print(f"          恢复命令：python novel.py learn --chapter {no}（或直接重跑 write/auto 续抽）", flush=True)
        return {"flags": 1}, str(e)

    try:
        agents.rollup_summaries(db, pid, no, None if getattr(llm, "offline_summary", False) else llm, cfg)
    except Exception as e:  # noqa: BLE001
        print(f"[摘要] 阶段综述更新失败（不影响正文）：{e}")
    return stats, ""


def _safe_save_chapter_file(cfg: dict, no: int, title: str, text: str, slug: str) -> tuple[Path | None, str]:
    try:
        return save_chapter_file(cfg, no, title, text, slug), ""
    except OSError as e:
        print(f"[副本失败] 第{no}章数据库已提交，但写入正文副本文件失败：{e}", flush=True)
        print(f"          可重试命令：python novel.py sync-files --chapter {no}", flush=True)
        return None, str(e)


def run_chapter(db: DB, pid: int, project, cfg: dict, llm: BaseLLM, no: int,
                stream: bool = True, force: bool = False,
                auto_plan: int = 5, extra: str = "") -> dict:
    ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
    if ch and (ch["text"] or "").strip() and not force:
        if no in pending_extract_chapters(db, pid):
            # 同一版正文恢复抽取，无需重新生成正文
            text = ch["text"]
            title = ch["title"] or f"第{no}章"
            wc = word_count(text)
            cur_hash = chapter_text_hash(ch)
            outline_text = render_outline(DB.jloads(ch["outline"], {}))
            _rule("═")
            print(f"[恢复抽取] 第{no}章《{title}》已有正文（{wc}字）但抽取未完成，直接对当前版本恢复抽取…", flush=True)
            stats, err = _run_extract_for_saved(db, pid, project, cfg, llm, no, outline_text, text, cur_hash)
            if err:
                _rule("═")
                return {"no": no, "words": wc, "issues": [], "stats": stats,
                        "extract_failed": True, "error": err, "resumed": True, "path": ""}
            path, file_err = _safe_save_chapter_file(cfg, no, title, text, project["slug"])
            db.log(pid, "resume_extract", f"第{no}章恢复抽取完成 {stats}")
            db.commit()
            _rule("─")
            print(f"[完成] 第{no}章恢复抽取完成（{wc} 字）"
                  + f" ｜ 新建人物 {stats.get('new_characters', 0)}"
                  + f" ｜ 事件 {stats.get('events', 0)}"
                  + f" ｜ 新伏笔 {stats.get('fs_planted', 0)} 回收 {stats.get('fs_resolved', 0)}")
            _rule("═")
            return {"no": no, "words": wc, "issues": [], "stats": stats, "resumed": True,
                    "path": str(path) if path else "", "file_sync_error": file_err}
        print(f"[跳过] 第{no}章已有正文（{ch['word_count']}字）。要重写请加 --force。")
        return {"no": no, "skipped": True}

    from . import creative, story_state, workflow
    passed_arc = None
    if creative.enabled(cfg, llm) and story_state.enabled(cfg, llm, "arc_review_v2"):
        try:
            every = story_state.arc_every(cfg)
            boundary = ((no - 1) // every) * every
            if boundary:
                passed_arc = story_state.arc_review(db, pid, dict(project), cfg, llm, boundary)
        except (story_state.StoryError, LLMError, TimeoutError, ValueError, TypeError, KeyError) as e:
            raise PipelineError(f"跨章审核未通过，停止写第{no}章：{e}") from e

    ch = ensure_outline(db, pid, project, cfg, llm, no, auto_plan)
    if passed_arc and no == boundary + 1 and not force and workflow.enabled(cfg, llm, "dynamic_outline_v2"):
        try:
            if workflow.adapt(db, pid, dict(project), cfg, llm, no, passed_arc):
                print("[V2] 已按阶段审查调整未创作大纲", flush=True)
            ch = db.one("SELECT * FROM chapter WHERE project_id=? AND no=?", (pid, no))
        except (LLMError, TimeoutError, ValueError, TypeError, KeyError) as e:
            raise PipelineError(f"动态大纲调整失败，停止写第{no}章：{e}") from e
    basis = workflow.chapter_basis(db, pid, no) if creative.enabled(cfg, llm) else None
    if force and basis is not None:
        with db.transaction():
            workflow.clear(db, pid, no)
    ctx = build_context(db, pid, no, cfg, project)
    outline_text = ctx["outline_text"]

    _rule("═")
    print(f"  第 {no} 章 · {ch['title'] or '（未命名）'}   ｜ 上下文 {ctx['chars']} 字 ｜ 目标 {ctx['words']} 字")
    _rule("─")
    if not stream:
        print(render_outline(ctx["outline"])[:600])

    prev_rows = db.q(
        "SELECT no, title, text FROM chapter WHERE project_id=? AND no>=? AND no<? AND text<>'' ORDER BY no",
        (pid, max(1, no - 5), no),
    )
    prev_texts = [(int(r["no"]), f"# 第{r['no']}章 {r['title']}\n\n{r['text']}") for r in prev_rows]
    title = ch["title"] or f"第{no}章"
    if creative.enabled(cfg, llm):
        try:
            text, issues = creative.compose(db, pid, project, cfg, llm, no, title, ctx, prev_texts, stream, extra, resume=not force)
        except creative.CreativeError as e:
            raise PipelineError(f"第{no}章 V2 创作中止：{e}") from e
        wc = word_count(text)
    else:
        # 1) 写作
        try:
            text = agents.write(llm, ctx, stream=stream, extra=extra)
        except LLMError as e:
            raise PipelineError(f"写作失败：{e}") from e
        if not text or word_count(text) < 150:
            raise PipelineError(f"第{no}章输出过短（{word_count(text)}字），已中止，请检查模型配置")
        wc = word_count(text)
        if not stream:
            print(text, flush=True)
        print(f"\n[初稿] {wc} 字", flush=True)

        # 2) 审稿 + 修订；审核不可用或严重问题未解决时禁止落盘。
        issues = []
        wcfg = cfg.get("writing", {})
        changed_since_review = False
        if wcfg.get("critique", True):
            print("[审稿] 一致性检查…", flush=True)
            try:
                issues = agents.critique(llm, critic_context(db, pid, no, ctx), text)
            except LLMError as e:
                raise PipelineError(f"第{no}章审稿失败，正文未保存：{e}") from e
            high = [i for i in issues if i["severity"] == "high"]
            mid = [i for i in issues if i["severity"] == "mid"]
            print(f"[审稿] 发现 {len(issues)} 个问题（high {len(high)} / mid {len(mid)}）")
            for i in issues[:6]:
                print(f"       · [{i['severity']}] {i['kind']}：{truncate(i['message'], 90)}")
            if high or len(mid) >= 2:
                if not wcfg.get("auto_revise", True):
                    raise PipelineError(f"第{no}章审稿存在阻断问题且自动修订已禁用，正文未保存")
                print("[修订] 按问题重写全章…", flush=True)
                try:
                    fixed = agents.revise(llm, ctx, text, high + mid, stream=stream)
                except LLMError as e:
                    raise PipelineError(f"第{no}章修订失败，正文未保存：{e}") from e
                if word_count(fixed) < int(wc * 0.55):
                    raise PipelineError(f"第{no}章修订稿明显偏短，正文未保存")
                text, wc = fixed, word_count(fixed)
                changed_since_review = True
                print(f"[修订] 完成，{wc} 字")

        # 2.5) 100分制质量评分门禁 + 低于及格线自动打回重写循环
        from . import scorer
        min_sc = int(wcfg.get("min_score", scorer.DEFAULT_MIN_SCORE) or scorer.DEFAULT_MIN_SCORE)
        max_rewrites = int(wcfg.get("max_score_rewrites", 3) or 3)
        outline_dict = DB.jloads(ch["outline"], {}) if ch else {}

        for attempt in range(1, max_rewrites + 2):
            full_raw = f"# 第{no}章 {title}\n\n{text}"
            rep = scorer.score_chapter(
                full_raw, slug=project["slug"], chapter_no=no, outline=outline_dict, prev_texts=prev_texts, min_score=min_sc, has_header=True
            )
            print(scorer.format_score_report(rep, verbose=True), flush=True)
            if rep["passed"]:
                break
            if attempt > max_rewrites:
                raise PipelineError(
                    f"第{no}章连续自动重写 {max_rewrites} 次后仍未达标（{rep['score']}/{min_sc}分，红线 {len(rep['vetoes'])} 条），已阻断落盘！"
                )
            print(f"[自动重写 {attempt}/{max_rewrites}] 第{no}章低于 {min_sc} 分或命中红线，正按扣分处方全章重写…", flush=True)
            score_issues = [
                {"severity": "high", "kind": v["code"], "message": v["message"], "evidence": "红线否决", "fix": v["fix"]}
                for v in rep["vetoes"]
            ] + [
                {"severity": "high", "kind": d["dim"], "message": d["reason"], "evidence": f"{d['points']}分", "fix": d["fix"]}
                for d in rep["deductions"]
            ]
            try:
                text = agents.revise(llm, ctx, text, score_issues, stream=stream)
            except LLMError as e:
                raise PipelineError(f"第{no}章评分修订失败，正文未保存：{e}") from e
            wc = word_count(text)
            changed_since_review = True

        # 对最终版本重新审稿。首次通过不意味着后续重写稿仍然合格。
        if wcfg.get("critique", True) and changed_since_review:
            print("[复审] 校验最终修订稿…", flush=True)
            try:
                issues = agents.critique(llm, critic_context(db, pid, no, ctx), text)
            except LLMError as e:
                raise PipelineError(f"第{no}章最终复审失败，正文未保存：{e}") from e
            high = [i for i in issues if i["severity"] == "high"]
            mid = [i for i in issues if i["severity"] == "mid"]
            if high or len(mid) >= 2:
                raise PipelineError(
                    f"第{no}章最终复审仍有阻断问题（high {len(high)} / mid {len(mid)}），正文未保存"
                )

    # 3) 落盘（正文入库为 pending，数据库提交后再同步生成文件副本）
    with db.transaction():
        if basis is not None and workflow.chapter_basis(db, pid, no) != basis:
            raise PipelineError(f"第{no}章创作期间正文或大纲已变化，拒绝覆盖新版本")
        cur_hash = save_chapter_text(db, pid, no, text, title, commit=False)
        workflow.clear(db, pid, no)
    path, file_err = _safe_save_chapter_file(cfg, no, title, text, project["slug"])
    pf = cfg.get("platform", {})
    lo, hi = int(pf.get("min_chapter_words", 1000)), int(pf.get("max_chapter_words", 50000))
    if wc < lo:
        print(f"[平台] ⚠ 本章 {wc} 字，低于平台单章最低 {lo} 字，无法发布")
    elif wc > hi:
        print(f"[平台] ⚠ 本章 {wc} 字，超过平台单章上限 {hi} 字，建议拆章")

    # 4) 统一抽取校验与入库 + 滚动摘要
    stats, err = _run_extract_for_saved(db, pid, project, cfg, llm, no, outline_text, text, cur_hash)
    if err:
        db.log(pid, "extract_failed", f"第{no}章 {wc}字 抽取失败：{err[:120]}")
        db.commit()
        _rule("═")
        return {
            "no": no, "words": wc, "issues": issues, "stats": stats,
            "extract_failed": True, "error": err,
            "path": str(path) if path else "", "file_sync_error": file_err,
        }

    db.log(pid, "write", f"第{no}章 {wc}字 {stats}")
    db.commit()

    _rule("─")
    print(f"[完成] 第{no}章 {wc} 字"
          + (f" ｜ 新建人物 {stats.get('new_characters', 0)}" if stats else "")
          + (f" ｜ 事件 {stats.get('events', 0)}" if stats else "")
          + (f" ｜ 新伏笔 {stats.get('fs_planted', 0)} 回收 {stats.get('fs_resolved', 0)}" if stats else ""))
    if path:
        print(f"[落盘] {path.relative_to(path.parents[1]) if path.parents else path}")
    if stats.get("flags"):
        print(f"[注意] 有 {stats['flags']} 个一致性问题，运行 `python novel.py flags` 查看")
    _rule("═")
    return {
        "no": no, "words": wc, "issues": issues, "stats": stats,
        "path": str(path) if path else "", "file_sync_error": file_err,
    }


def run_batch(db: DB, pid: int, project, cfg: dict, llm: BaseLLM, count: int,
              start: int | None = None, stream: bool = True, force: bool = False,
              auto_plan: int = 5, stop_on_flag: bool = False) -> dict:
    done = []
    stopped_extract = 0
    stopped_error = 0
    no = start if start else next_chapter_no(db, pid)
    for i in range(count):
        try:
            r = run_chapter(db, pid, project, cfg, llm, no, stream=stream,
                            force=force, auto_plan=max(auto_plan, 1))
        except (PipelineError, LLMError) as e:
            stopped_error = no
            print(f"\n[中止] 第{no}章：{e}")
            break
        except KeyboardInterrupt:
            stopped_error = no
            print("\n[中断] 已保存已完成章节，下次运行会自动续写。")
            break
        if r.get("extract_failed"):
            stopped_extract = no
            print(f"[停止] 第{no}章记忆抽取失败，已中止本批后续章节；恢复抽取后再继续推进。")
            break
        if r.get("skipped"):
            no += 1
            continue
        done.append(r)
        if stop_on_flag and r.get("stats", {}).get("flags"):
            print("[停止] 出现一致性问题，按 --stop-on-flag 中止。")
            break
        no += 1
    total = sum(d.get("words", 0) for d in done)
    pending = pending_extract_chapters(db, pid)
    print(f"\n本次完成 {len(done)} 章，共 {total} 字。")
    if pending:
        print(f"⚠ 待抽取章节：第 {'、'.join(str(x) for x in pending)} 章（运行 `python novel.py learn --chapter {pending[0]}` 恢复抽取）")
    return {
        "chapters": done,
        "words": total,
        "stopped_on_extract_error": stopped_extract,
        "stopped_on_error": stopped_error,
        "pending_extract": pending,
    }
