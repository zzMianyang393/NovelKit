"""Explicit, bounded backfill of version-bound historical story memory."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import story_state
from .config import active_slug, load_config, path_of
from .db import DB
from .llm import LLMError, MockLLM, build_llm


def status(db, pid, start, end):
    if not 1 <= start <= end or end - start >= 20:
        raise ValueError("每次只允许检查连续1至20章")
    rows = db.q("SELECT no,text FROM chapter WHERE project_id=? AND no BETWEEN ? AND ? ORDER BY no", (pid, start, end))
    bodies = {r["no"]: r["text"] for r in rows}
    _, issues = story_state.projection(db, pid, end + 1)
    return [{"chapter": no, "status": "missing_body" if not (bodies.get(no) or "").strip() else "needs_backfill" if no in issues else "current"} for no in range(start, end+1)]


def run(db, pid, cfg, llm, start, end, *, recheck_exposed=False):
    if isinstance(llm, MockLLM):
        raise ValueError("禁止用离线演示模型回填正式认知")
    status(db, pid, start, end)  # Validate bounds before entering the loop.
    if story_state.quarantined(db, pid):
        _, earlier = story_state.projection(db, pid, start)
        affected = [ch for ch, problems in earlier.items()
                    if any(p.startswith(("quarantined:", "dependency:", "belief_dependency:"))
                           or p == "stale_dependencies" for p in problems)]
        if affected:
            raise story_state.StoryError(f"先重建第{min(affected)}章的受影响记忆，再处理后续章节")
    for no in range(start, end+1):
        item = status(db, pid, no, no)[0]
        if item["status"] == "missing_body":
            raise ValueError(f"第{no}章缺少正文，停止连续回填")
        if item["status"] == "current":
            if not recheck_exposed:
                continue
            risks = story_state.repair_status(db, pid)
            if no not in risks["review_only_chapters"] + risks["legacy_untracked_chapters"]:
                continue
        row = db.one("SELECT text,outline FROM chapter WHERE project_id=? AND no=?", (pid, no))
        prior = story_state.context(db, pid, no, DB.jloads(row["outline"], {}), int(cfg.get("writing", {}).get("story_context_chars", 3000)))
        story_state.capture(db, pid, no, row["text"], prior, llm, require_current=True)
        if status(db, pid, no, no)[0]["status"] != "current":
            raise story_state.StoryError(f"第{no}章重建后仍有无效依赖，停止回填")
    return status(db, pid, start, end)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--project", default="")
    ap.add_argument("--db", type=Path)
    ap.add_argument("--from", dest="start", type=int, required=True)
    ap.add_argument("--to", dest="end", type=int, required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--recheck-exposed", action="store_true", help="同时重抽暴露风险或旧版无法追踪的章节，须显式--apply")
    args = ap.parse_args(argv)
    if args.recheck_exposed and not args.apply:
        ap.error("--recheck-exposed 需要 --apply")
    cfg = load_config()
    db = DB(args.db or path_of(cfg, "db"), readonly=not args.apply)
    try:
        project = db.project(active_slug(cfg, args.project))
        if not project:
            raise ValueError("项目不存在，请指定--project")
        pid = project["id"]
        result = run(db, pid, cfg, build_llm(cfg), args.start, args.end, recheck_exposed=args.recheck_exposed) if args.apply else status(db, pid, args.start, args.end)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, LLMError, OSError) as e:
        print(f"[停止] {e}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
