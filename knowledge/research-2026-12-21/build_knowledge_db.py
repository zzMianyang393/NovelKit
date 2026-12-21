#!/usr/bin/env python3
"""Build a standalone, derived, candidate-only SQLite knowledge database."""
import argparse
import json
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent

def load_jsonl(name):
    return [json.loads(line) for line in (ROOT / name).read_text(encoding="utf-8").splitlines() if line.strip()]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "knowledge.sqlite3")
    args = parser.parse_args()
    path = args.output.resolve()
    if path.exists():
        raise SystemExit("Refusing to overwrite existing database: " + str(path))
    experiences = load_jsonl("experiences.jsonl")
    legacy = load_jsonl("legacy_db_candidates.jsonl")
    sources = json.loads((ROOT / "sources.json").read_text(encoding="utf-8"))
    metrics = json.loads((ROOT / "research_metrics.json").read_text(encoding="utf-8"))
    source_ids = {s["id"] for s in sources}
    assert len(source_ids) == len(sources)
    all_rows = experiences + legacy
    assert len({r["id"] for r in all_rows}) == len(all_rows)
    for row in all_rows:
        assert row["status"] == "candidate" and row["mandatory"] is False
        assert set(row.get("source_ids", [row.get("source_id")])).issubset(source_ids)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = sqlite3.connect(path)
        with conn:
            conn.executescript("""CREATE TABLE source(id TEXT PRIMARY KEY, date TEXT NOT NULL, artifact TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE experience(id TEXT PRIMARY KEY, category TEXT NOT NULL, status TEXT NOT NULL CHECK(status='candidate'), mandatory INTEGER NOT NULL CHECK(mandatory=0), claim TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE experience_source(experience_id TEXT NOT NULL REFERENCES experience(id), source_id TEXT NOT NULL REFERENCES source(id), PRIMARY KEY(experience_id,source_id));
CREATE TABLE research_snapshot(name TEXT PRIMARY KEY, payload TEXT NOT NULL);""")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.executemany("INSERT INTO source VALUES(?,?,?,?)", [(s["id"],s["date"],s["artifact"],json.dumps(s,ensure_ascii=False)) for s in sources])
            conn.executemany("INSERT INTO experience VALUES(?,?,?,?,?,?)", [(r["id"],r["category"],r["status"],int(r["mandatory"]),r["claim"],json.dumps(r,ensure_ascii=False)) for r in all_rows])
            links = [(r["id"],s) for r in all_rows for s in r.get("source_ids",[r.get("source_id")])]
            conn.executemany("INSERT INTO experience_source VALUES(?,?)", links)
            conn.execute("INSERT INTO research_snapshot VALUES(?,?)", ("2026-12-21",json.dumps(metrics,ensure_ascii=False)))
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
            assert conn.execute("SELECT COUNT(*) FROM experience").fetchone()[0] == len(all_rows)
        conn.close()
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        path.unlink(missing_ok=True)
        raise
    print(f"Built {path}: {len(experiences)} thematic candidates + {len(legacy)} historical candidate summaries; {len(sources)} source groups. No approved rules.")

if __name__ == "__main__":
    main()

