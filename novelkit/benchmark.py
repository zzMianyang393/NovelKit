"""Prepare blinded consecutive-chapter comparisons and aggregate human scores."""
from __future__ import annotations

import argparse
import hashlib
import json
import secrets
from pathlib import Path

from .db import DB

DIMENSIONS = ("plot", "character", "prose", "pacing", "continuity", "read_on")


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def snapshot(path, slug, start, end):
    db = DB(path, readonly=True)
    try:
        p = db.project(slug)
        if not p:
            raise ValueError("对照作品不存在")
        rows = db.q("SELECT no,title,text FROM chapter WHERE project_id=? AND no BETWEEN ? AND ? ORDER BY no", (p["id"], start, end))
        if [r["no"] for r in rows] != list(range(start, end+1)) or any(not (r["text"] or "").strip() for r in rows):
            raise ValueError("对照实验必须包含指定范围内的全部连续正文")
        book = {k: p[k] for k in ("title", "genre", "premise", "pov", "target_words")}
        return book, "\n\n".join(f"# 第{r['no']}章 {r['title']}\n\n{r['text']}" for r in rows) + "\n"
    finally:
        db.close()


def prepare(v1, v2, slug, start, end, out):
    if not 1 <= start <= end or end - start >= 50 or Path(v1).resolve() == Path(v2).resolve():
        raise ValueError("需要两个独立数据库及连续1至50章")
    b1, t1 = snapshot(v1, slug, start, end)
    b2, t2 = snapshot(v2, slug, start, end)
    if b1 != b2:
        raise ValueError("作品基础设定不同，不能直接进行配对盲评")
    if t1 == t2:
        raise ValueError("两份正文完全相同，不具备比较意义")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    blind = out / "blind"
    blind.mkdir()
    labels = ["V1", "V2"] if secrets.randbelow(2) else ["V2", "V1"]
    texts = {"V1": t1, "V2": t2}
    key = {"id": secrets.token_hex(12), "range": [start, end], "labels": dict(zip(("A", "B"), labels)), "hashes": {}}
    for label, version in key["labels"].items():
        text = texts[version]
        (blind / f"{label}.md").write_text(text, encoding="utf-8", newline="\n")
        key["hashes"][label] = _hash(text)
    _write(out / "private_key.json", key)
    _write(blind / "rating.json", {"id": key["id"], "reviewer": "", "scores": {label: {d: None for d in DIMENSIONS} for label in ("A", "B")}, "preference": "", "notes": ""})
    return blind


def aggregate(out, rating_paths):
    out = Path(out)
    key = _load(out / "private_key.json")
    for label in ("A", "B"):
        if _hash((out / "blind" / f"{label}.md").read_text(encoding="utf-8")) != key["hashes"][label]:
            raise ValueError("盲评正文版本已变化")
    reviewers = set()
    totals = {v: {d: 0 for d in DIMENSIONS} for v in ("V1", "V2")}
    votes = {"V1": 0, "V2": 0, "tie": 0}
    for path in rating_paths:
        r = _load(Path(path))
        name = r.get("reviewer")
        if r.get("id") != key["id"] or not isinstance(name, str) or not name.strip() or name.strip() in reviewers or r.get("preference") not in ("A", "B", "tie"):
            raise ValueError("盲评版本、评审身份或偏好无效")
        scores = r.get("scores")
        if not isinstance(scores, dict) or set(scores) != {"A", "B"}:
            raise ValueError("盲评必须填写A、B两组评分")
        reviewers.add(name.strip())
        for label, version in key["labels"].items():
            rating = scores[label]
            if not isinstance(rating, dict) or set(rating) != set(DIMENSIONS) or any(type(v) is not int or not 1 <= v <= 10 for v in rating.values()):
                raise ValueError("六项评分均须为1至10的整数")
            for d in DIMENSIONS:
                totals[version][d] += rating[d]
        votes[key["labels"].get(r["preference"], "tie")] += 1
    n = len(reviewers)
    if not n:
        raise ValueError("至少需要一份人工评分")
    means = {v: {d: round(x/n, 3) for d, x in scores.items()} for v, scores in totals.items()}
    return {"reviewers": n, "range": key["range"], "mean_scores": means, "delta_v2_minus_v1": {d: round((totals["V2"][d]-totals["V1"][d])/n, 3) for d in DIMENSIONS}, "preferences": votes, "note": "人工配对评分描述性统计；不自动证明因果提升、显著性或真实作者身份。"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare")
    for k in ("v1", "v2", "out"):
        p.add_argument("--"+k, type=Path, required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--from", dest="start", type=int, required=True)
    p.add_argument("--to", dest="end", type=int, required=True)
    p = sub.add_parser("score")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("ratings", nargs="+", type=Path)
    args = ap.parse_args(argv)
    try:
        if args.action == "prepare":
            print(prepare(args.v1, args.v2, args.project, args.start, args.end, args.out))
        else:
            print(json.dumps(aggregate(args.out, args.ratings), ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError) as e:
        print(f"[停止] {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
