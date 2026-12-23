"""备份 / 恢复 / 安全清理。

破坏性操作的统一原则：默认只预览（dry-run），必须显式 --yes 才执行；执行前自动做一次快照，可用 restore 撤销。
快照是 zip，存放在 `备份/snapshots/`，内容：
  db/novel.db        （用 SQLite 在线备份 API 生成，保证一致）
  config.json
  设定/ 稿件/ chapters/ exports/ 文库/   （存在则收录）
"""
from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

SNAP_DIR = Path("备份") / "snapshots"
CONTENT_DIRS = ("设定", "稿件", "chapters", "exports", "文库")
DB_ARC = "db/novel.db"

# 每个项目表里与 project 关联的列（chunk_fts 通过 chunk.id 关联，单独处理）
PROJECT_TABLES = (
    "creative_checkpoint", "craft_case", "flag", "summary", "foreshadow", "timeline_event", "world_entry", "relation_history", "relation",
    "character_state", "character", "chapter", "volume", "chunk", "run_log", "metric", "chapter_version", "note",
)


def _stamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _safe_label(label: str) -> str:
    keep = "".join(c for c in (label or "") if c.isalnum() or c in "-_")
    return keep[:40]


def _db_snapshot(db_path: Path, dest: Path) -> None:
    src = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def create_snapshot(db_path: Path, config_path: Path | None, label: str = "manual",
                    root: Path = Path(".")) -> Path:
    snap_dir = root / SNAP_DIR
    snap_dir.mkdir(parents=True, exist_ok=True)
    name = f"{_stamp()}_{_safe_label(label) or 'snapshot'}.zip"
    out = snap_dir / name
    with tempfile.TemporaryDirectory() as td, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        if db_path.exists():
            tmp_db = Path(td) / "novel.db"
            _db_snapshot(db_path, tmp_db)
            z.write(tmp_db, DB_ARC)
        if config_path and config_path.exists():
            z.write(config_path, "config.json")
        for d in CONTENT_DIRS:
            base = root / d
            if not base.exists():
                continue
            for f in base.rglob("*"):
                if f.is_file():
                    z.write(f, f.relative_to(root).as_posix())
    return out


def list_snapshots(root: Path = Path(".")) -> list[Path]:
    d = root / SNAP_DIR
    return sorted(d.glob("*.zip"), key=lambda f: (f.stat().st_mtime_ns, f.name), reverse=True) if d.exists() else []


def resolve_snapshot(ref: str, root: Path = Path(".")) -> Path:
    """ref 可以是 zip 路径、快照文件名，或 'latest'。"""
    if ref in ("", "latest"):
        snaps = list_snapshots(root)
        if not snaps:
            raise ValueError("没有可用快照")
        return snaps[0]
    p = Path(ref)
    if p.exists():
        return p
    p2 = root / SNAP_DIR / ref
    if p2.exists():
        return p2
    raise ValueError(f"找不到快照：{ref}")


def snapshot_info(zpath: Path) -> dict:
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
    return {
        "file": zpath.name,
        "size": zpath.stat().st_size,
        "files": len(names),
        "has_db": DB_ARC in names,
    }


def restore_snapshot(zpath: Path, db_path: Path, config_path: Path | None,
                     root: Path = Path("."), restore_config: bool = False) -> list[str]:
    """用快照覆盖当前 db 与内容目录。调用方应先自动做一次“恢复前快照”。"""
    done: list[str] = []
    with zipfile.ZipFile(zpath) as z:
        bad = z.testzip()
        if bad:
            raise ValueError(f"快照损坏：{bad}")
        names = z.namelist()
        for n in names:  # 防路径穿越
            if n.startswith("/") or ".." in Path(n).parts:
                raise ValueError(f"快照含非法路径：{n}")
        if DB_ARC in names:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            for suffix in ("", "-wal", "-shm"):
                f = Path(str(db_path) + suffix)
                if f.exists():
                    f.unlink()
            with z.open(DB_ARC) as src, open(db_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            done.append(str(db_path))
        for d in CONTENT_DIRS:
            members = [n for n in names if n.startswith(d + "/")]
            if not members:
                continue
            target = root / d
            if target.exists():
                shutil.rmtree(target)
            for n in members:
                z.extract(n, root)
            done.append(d + "/")
        if restore_config and "config.json" in names and config_path:
            with z.open("config.json") as src, open(config_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
            done.append("config.json")
    return done


# ---------------- 清理 ----------------

def plan_clean_project(db_path: Path, slug: str, root: Path = Path("."),
                       with_files: bool = True, with_chapters_dir: bool = False) -> dict:
    """列出清理某个项目将影响的内容（不做任何修改）。"""
    plan: dict = {"slug": slug, "rows": {}, "paths": []}
    if db_path.exists():
        conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        try:
            row = conn.execute("SELECT id, title FROM project WHERE slug=?", (slug,)).fetchone()
            if row:
                pid = row[0]
                plan["title"] = row[1]
                plan["pid"] = pid
                plan["rows"]["project"] = 1
                for t in PROJECT_TABLES:
                    try:
                        n = conn.execute(f"SELECT COUNT(*) FROM {t} WHERE project_id=?", (pid,)).fetchone()[0]
                    except sqlite3.OperationalError:  # 旧库还没有该表
                        continue
                    if n:
                        plan["rows"][t] = n
        finally:
            conn.close()
    if with_files:
        for d in ("设定", "稿件"):
            p = root / d / slug
            if p.exists():
                plan["paths"].append(p)
        cdir = root / "chapters" / slug
        if cdir.exists():
            plan["paths"].append(cdir)
        for d in ("文库", "exports"):
            base = root / d
            if base.exists():
                plan["paths"].extend(p for p in base.iterdir() if p.name.startswith(slug))
    if with_chapters_dir and (root / "chapters").exists():
        plan["paths"].extend(p for p in (root / "chapters").iterdir() if p.is_file())
    return plan


def apply_clean_project(db_path: Path, plan: dict) -> None:
    pid = plan.get("pid")
    if pid and db_path.exists():
        conn = sqlite3.connect(str(db_path))
        try:
            ids = [r[0] for r in conn.execute("SELECT id FROM chunk WHERE project_id=?", (pid,))]
            conn.executemany("DELETE FROM chunk_fts WHERE rowid=?", [(i,) for i in ids])
            for t in PROJECT_TABLES:
                try:
                    conn.execute(f"DELETE FROM {t} WHERE project_id=?", (pid,))
                except sqlite3.OperationalError:
                    pass
            conn.execute("DELETE FROM project WHERE id=?", (pid,))
            conn.commit()
        finally:
            conn.close()
    for p in plan.get("paths", []):
        p = Path(p)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink()


def human_size(n: int) -> str:
    f = float(n)
    for u in ("B", "KB", "MB", "GB"):
        if f < 1024 or u == "GB":
            return f"{f:.0f}{u}" if u == "B" else f"{f:.1f}{u}"
        f /= 1024
    return f"{n}B"
