"""Rebuild legacy derived memory in a separate, resumable database, never in canon."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from . import agents, knowledge
from .config import load_config
from .db import DB, text_digest
from .llm import MockLLM, build_llm
from .textutil import word_count


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def source_snapshot(path, slug):
    db = DB(path, readonly=True)
    try:
        db.conn.execute("BEGIN")
        p = db.project(slug)
        if not p:
            raise ValueError("作品不存在")
        book = {k: p[k] for k in ("slug", "title", "genre", "premise", "style", "pov", "target_words", "tone", "meta", "platform")}
        chapters = [dict(r) for r in db.q("SELECT no,title,outline,text,status,arc,volume_no FROM chapter WHERE project_id=? ORDER BY no", (p["id"],))]
        volumes = [dict(r) for r in db.q("SELECT no,title,theme,from_ch,to_ch,synopsis,status FROM volume WHERE project_id=? ORDER BY no", (p["id"],))]
        written = [r["no"] for r in chapters if (r["text"] or "").strip()]
        if not written or written != list(range(1, max(written)+1)):
            raise ValueError("需要从第1章起连续的正式正文")
        return {"book": book, "chapters": chapters, "volumes": volumes}
    finally:
        db.close()


def revision_basis(snapshot):
    # Same explicit version protocol as revision_batch.signature.
    book = {k: v for k, v in snapshot["book"].items() if k != "platform"}
    rows = {str(r["no"]): digest({k: r[k] for k in ("no", "title", "outline", "text")})
            for r in snapshot["chapters"] if (r["text"] or "").strip()}
    return digest([book, rows])


def _candidate(snapshot, packet, report):
    if packet is None:
        if report is not None:
            raise ValueError("复审报告必须对应候选包")
        return {}
    if not isinstance(packet, dict) or packet.get("basis") != revision_basis(snapshot) or packet.get("project") != snapshot["book"]["slug"]:
        raise ValueError("候选包来源版本不一致")
    if not isinstance(report, dict) or report.get("packet_hash") != digest(packet) or report.get("status") != "scope_passed" or report.get("canonical_write_allowed") is not False:
        raise ValueError("需要与候选包绑定且限定范围通过的复审报告")
    start, end = packet.get("start"), packet.get("end")
    rows = {str(r["no"]): r for r in snapshot["chapters"] if (r["text"] or "").strip()}
    if type(start) is not int or type(end) is not int or not 1 <= start <= end or end-start >= 5 or str(end) not in rows:
        raise ValueError("候选范围无效")
    bodies = packet.get("bodies")
    if not isinstance(bodies, dict) or not bodies:
        raise ValueError("候选正文为空")
    for key, value in bodies.items():
        if key not in {str(n) for n in range(start, end+1)} or key not in rows or not isinstance(value, str) or word_count(value) < 150 or value == rows[key]["text"]:
            raise ValueError("候选正文或章号无效")
    return bodies


def _seed(bible):
    if not isinstance(bible, dict):
        raise ValueError("需要人工确认的开书设定JSON")
    # Copy author-approved initial facts only; book and volume plans come from source.
    out = {}
    for key in ("characters", "world", "relations", "events", "foreshadows"):
        rows = bible.get(key, [])
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError(f"开书设定 {key} 格式错误")
        out[key] = rows
    if not any(out.values()):
        raise ValueError("开书设定为空；不从旧派生记忆猜测原始设定")
    if any(e.get("chapter_no", 0) not in (0, None) for e in out["events"]) or any(f.get("planted_chapter", 0) not in (0, None) or f.get("status", "open") != "open" or f.get("payoff_chapter", 0) not in (0, None) or f.get("clues") for f in out["foreshadows"]):
        raise ValueError("开书设定不能包含正文事件或已推进/兑现的伏笔")
    return out


def _write_json(path, value):
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)


def prepare(source, slug, bible, out, packet=None, report=None):
    source, out = Path(source).resolve(), Path(out).resolve()
    original = source_snapshot(source, slug)
    seed = _seed(bible)
    replacements = _candidate(original, packet, report)
    chapters = [dict(r, text=replacements.get(str(r["no"]), r["text"])) for r in original["chapters"]]
    payload = {"protocol": 1, "source": str(source), "source_digest": digest(original), "slug": slug,
               "book": original["book"], "chapters": chapters, "volumes": original["volumes"],
               "seed": seed, "changed": sorted(map(int, replacements)), "review_scope": report.get("reviewed") if report else None}
    out.mkdir(parents=True, exist_ok=False)
    db = DB(out / "candidate.db")
    try:
        p = payload["book"]
        pid = db.create_project(slug, p["title"], **{k: p[k] for k in ("genre", "premise", "style", "pov", "target_words", "platform")},
                                tone=DB.jloads(p["tone"], {}), meta=DB.jloads(p["meta"], {}))
        with db.transaction():
            for v in payload["volumes"]:
                db.ex("INSERT INTO volume(project_id,no,title,theme,from_ch,to_ch,synopsis,status) VALUES(?,?,?,?,?,?,?,?)", (pid, *[v[k] for k in ("no", "title", "theme", "from_ch", "to_ch", "synopsis", "status")]))
            for r in chapters:
                db.ex("INSERT INTO chapter(project_id,no,title,outline,arc,volume_no,status) VALUES(?,?,?,?,?,?,'planned')", (pid, *[r[k] for k in ("no", "title", "outline", "arc", "volume_no")]))
        knowledge.seed_bible(db, pid, seed)
        with db.transaction():
            db.log(pid, "rebuild_workspace_v2", digest(payload))
        _write_json(out / "input.json", payload)
    finally:
        db.close()
    return out


def _open(out):
    out = Path(out).resolve()
    payload = json.loads((out / "input.json").read_text(encoding="utf-8"))
    path = out / "candidate.db"
    source = Path(payload["source"])
    if payload.get("protocol") != 1 or not path.is_file() or path.is_symlink() or os.path.samefile(path, source):
        raise ValueError("不是独立重建工作区")
    if digest(source_snapshot(source, payload["slug"])) != payload["source_digest"]:
        raise ValueError("原作品版本已变化，停止使用旧重建工作区")
    db = DB(path)
    try:
        p = db.project(payload["slug"])
        if not p or db.val("SELECT COUNT(*) FROM project") != 1 or db.val("SELECT detail FROM run_log WHERE project_id=? AND action='rebuild_workspace_v2'", (p["id"],)) != digest(payload):
            raise ValueError("工作区清单与数据库不匹配")
        return db, dict(p), payload
    except Exception:
        db.close()
        raise


def _progress(db, pid, payload):
    rows = db.q("SELECT no,title,outline,arc,volume_no,text,status,text_hash,extract_status,extracted_hash FROM chapter WHERE project_id=? ORDER BY no", (pid,))
    if len(rows) != len(payload["chapters"]):
        raise ValueError("工作区章节集合已变化")
    done = 0
    for actual, expected in zip(rows, payload["chapters"]):
        if any(actual[k] != expected[k] for k in ("no", "title", "outline", "arc", "volume_no")):
            raise ValueError("工作区章节计划已变化")
        if actual["text"]:
            h = text_digest(expected["text"])
            if actual["no"] != done + 1 or actual["text"] != expected["text"] or actual["text_hash"] != h or actual["extract_status"] != "done" or actual["extracted_hash"] != h:
                raise ValueError("工作区正文或抽取状态已变化")
            done += 1
    return done


def advance(out, llm, cfg, limit=20):
    if isinstance(llm, MockLLM) or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("需要真实模型，每次最多重建20章")
    db, project, payload = _open(out)
    pid = project["id"]
    try:
        done = _progress(db, pid, payload)
        written = [r for r in payload["chapters"] if (r["text"] or "").strip()]
        for r in written[done:done+limit]:
            no, body = r["no"], r["text"]
            # Only already rebuilt facts and the current body enter the legacy extraction prompt.
            data = agents.extract(llm, db, pid, project, no, "", body)
            if not isinstance(data.get("summary"), str) or not data["summary"].strip():
                raise ValueError(f"第{no}章抽取缺少摘要")
            data = dict(data, title=r["title"])
            knowledge.validate_extraction(db, pid, no, data, text=body, slug=project["slug"])
            if digest(source_snapshot(payload["source"], payload["slug"])) != payload["source_digest"]:
                raise ValueError("抽取期间原作品版本已变化")
            with db.transaction():
                if _progress(db, pid, payload) != no-1:
                    raise ValueError("工作区进度发生并发变化")
                h = knowledge.save_chapter_text(db, pid, no, body, r["title"], commit=False)
                knowledge.apply_extraction_checked(db, pid, no, data, expected_hash=h, slug=project["slug"], commit=False)
                # Extraction may normalize a title; retain the source chapter title exactly.
                db.ex("UPDATE chapter SET title=?,status=? WHERE project_id=? AND no=?", (r["title"], "final" if r["status"] == "final" else "drafted", pid, no))
            done = no
        # Deterministic summaries, without extra model calls. Re-running repairs interrupted rollups.
        for no in range(1, done+1):
            agents.rollup_summaries(db, pid, no, None, cfg)
        return {"status": "legacy_memory_rebuilt" if done == len(written) else "partial", "completed": done, "total": len(written),
                "canonical_write_allowed": False, "database": str(Path(out).resolve() / "candidate.db"),
                "high_flags": db.val("SELECT COUNT(*) FROM flag WHERE project_id=? AND severity='high' AND resolved=0", (pid,))}
    finally:
        db.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare")
    for key in ("source", "bible", "out"):
        p.add_argument("--"+key, type=Path, required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--packet", type=Path)
    p.add_argument("--review", type=Path)
    p = sub.add_parser("advance")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--limit", type=int, default=20)
    args = ap.parse_args(argv)
    if args.action == "prepare":
        def read(path):
            return json.loads(path.read_text(encoding="utf-8-sig")) if path else None
        print(prepare(args.source, args.project, read(args.bible), args.out, read(args.packet), read(args.review)))
    else:
        cfg = load_config()
        print(json.dumps(advance(args.out, build_llm(cfg), cfg, args.limit), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
