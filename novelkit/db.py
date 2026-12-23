"""SQLite 访问层。"""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterable

SCHEMA = Path(__file__).with_name("schema.sql")


def text_digest(text: str | None) -> str:
    """正文规范化 SHA-256 摘要（空正文返回空串），用于正文与抽取版本绑定及并发校验。"""
    norm = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _migrate_v4(conn: sqlite3.Connection) -> None:
    """v4：正文版本哈希、抽取状态追踪、摘要过期标记；兼容回填旧库记录。"""
    ch_cols = {r[1] for r in conn.execute("PRAGMA table_info(chapter)")}
    for col, decl in (
        ("text_hash", "TEXT DEFAULT ''"),
        ("extract_status", "TEXT DEFAULT ''"),
        ("extracted_hash", "TEXT DEFAULT ''"),
        ("extract_error", "TEXT DEFAULT ''"),
        ("extract_json", "TEXT DEFAULT ''"),
    ):
        if col not in ch_cols:
            conn.execute(f"ALTER TABLE chapter ADD COLUMN {col} {decl}")

    sum_cols = {r[1] for r in conn.execute("PRAGMA table_info(summary)")}
    if "stale" not in sum_cols:
        conn.execute("ALTER TABLE summary ADD COLUMN stale INTEGER DEFAULT 0")

    # 兼容旧库：对已有正文的章节回填 text_hash 与 extract_status
    rows = list(conn.execute("SELECT id, project_id, no, text, summary FROM chapter WHERE trim(text)<>''"))
    for cid, pid, no, text, summary in rows:
        h = text_digest(text)
        has_fail = conn.execute(
            "SELECT 1 FROM flag WHERE project_id=? AND chapter_no=? AND kind='抽取失败' AND resolved=0 LIMIT 1",
            (pid, no),
        ).fetchone() is not None
        if has_fail:
            status, eh = "failed", ""
        else:
            has_derived = bool((summary or "").strip())
            if not has_derived:
                has_derived = conn.execute(
                    "SELECT 1 FROM timeline_event WHERE project_id=? AND chapter_no=? LIMIT 1",
                    (pid, no),
                ).fetchone() is not None
            if not has_derived:
                has_derived = conn.execute(
                    "SELECT 1 FROM character_state WHERE project_id=? AND chapter_no=? LIMIT 1",
                    (pid, no),
                ).fetchone() is not None
            status = "done" if has_derived else "pending"
            eh = h if has_derived else ""
        conn.execute(
            "UPDATE chapter SET text_hash=?, extract_status=?, extracted_hash=? WHERE id=?",
            (h, status, eh, cid),
        )


# 版本化迁移：每项 (版本号, SQL 脚本或可调用对象)。版本号必须递增且不可改动已发布的项。
# 新增表/列时在末尾追加一项；DB.user_version 记录已应用到哪一版（SQLite PRAGMA user_version）。
# 版本 1 为基线（schema.sql + 下面 _migrate 的补列），无需额外动作。
MIGRATIONS: list[tuple[int, "str | Callable[[sqlite3.Connection], None]"]] = [
    # v2：数值台账（境界/金钱/年龄等可计算设定，逐章记录，供 recap / ledger / 倒退检测使用）
    (2, """CREATE TABLE IF NOT EXISTS metric (
        id         INTEGER PRIMARY KEY,
        project_id INTEGER NOT NULL,
        subject    TEXT NOT NULL,
        name       TEXT NOT NULL,
        chapter_no INTEGER NOT NULL,
        value      REAL NOT NULL,
        unit       TEXT DEFAULT '',
        note       TEXT DEFAULT '',
        created_at TEXT DEFAULT '',
        UNIQUE(project_id, subject, name, chapter_no)
    );
    CREATE INDEX IF NOT EXISTS idx_metric_series ON metric(project_id, subject, name, chapter_no)"""),
    # v3：章节版本历史 + 章节批注清单
    (3, """CREATE TABLE IF NOT EXISTS chapter_version (
        id         INTEGER PRIMARY KEY,
        project_id INTEGER NOT NULL,
        chapter_no INTEGER NOT NULL,
        ver        INTEGER NOT NULL,
        title      TEXT DEFAULT '',
        text       TEXT DEFAULT '',
        word_count INTEGER DEFAULT 0,
        reason     TEXT DEFAULT '',
        created_at TEXT DEFAULT '',
        UNIQUE(project_id, chapter_no, ver)
    );
    CREATE INDEX IF NOT EXISTS idx_chver_ch ON chapter_version(project_id, chapter_no, ver);
    CREATE TABLE IF NOT EXISTS note (
        id          INTEGER PRIMARY KEY,
        project_id  INTEGER NOT NULL,
        chapter_no  INTEGER DEFAULT 0,
        kind        TEXT DEFAULT 'todo',
        content     TEXT NOT NULL,
        status      TEXT DEFAULT 'open',
        created_at  TEXT DEFAULT '',
        resolved_at TEXT DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_note_status ON note(project_id, status, chapter_no)"""),
    # v4：正文版本哈希、抽取状态、抽取原文快照与摘要过期标记
    (4, _migrate_v4),
    # v5: Preserve relation snapshots at their recorded chapter, not invented earlier dates.
    (5, """CREATE TABLE IF NOT EXISTS relation_history (
        project_id INTEGER NOT NULL,
        a_id INTEGER NOT NULL,
        b_id INTEGER NOT NULL,
        chapter_no INTEGER NOT NULL,
        kind TEXT DEFAULT '',
        strength INTEGER DEFAULT 5,
        note TEXT DEFAULT '',
        PRIMARY KEY(project_id, a_id, b_id, chapter_no)
    );
    INSERT OR IGNORE INTO relation_history(project_id,a_id,b_id,chapter_no,kind,strength,note)
    SELECT project_id,a_id,b_id,COALESCE(chapter_no,0),kind,strength,note FROM relation ORDER BY id"""),
]
CURRENT_VERSION = max([1] + [v for v, _ in MIGRATIONS])


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class DB:
    def __init__(self, path: str | Path, *, readonly: bool = False):
        self.path = str(path)
        if readonly:
            uri = Path(path).resolve().as_uri() + "?mode=ro"
            self.conn = sqlite3.connect(uri, uri=True, timeout=30)
            self.conn.row_factory = sqlite3.Row
            return
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=8000")
        try:
            self.conn.executescript(SCHEMA.read_text(encoding="utf-8"))
            self._migrate()
            self._run_migrations()
            self.conn.commit()
        except Exception:
            self.conn.close()  # 初始化失败时不要泄漏连接（Windows 下会锁住库文件）
            raise

    @property
    def user_version(self) -> int:
        return int(self.conn.execute("PRAGMA user_version").fetchone()[0])

    def _run_migrations(self) -> None:
        """按版本号顺序应用未执行的迁移；每项在事务内完成，失败即回滚并抛出。"""
        cur = self.user_version
        if cur == 0:
            cur = 1
            self.conn.execute("PRAGMA user_version=1")
        for ver, step in sorted(MIGRATIONS, key=lambda x: x[0]):
            if ver <= cur:
                continue
            try:
                self.conn.execute("BEGIN")
                if callable(step):
                    step(self.conn)
                else:
                    for stmt in [s for s in step.split(";") if s.strip()]:
                        self.conn.execute(stmt)
                self.conn.execute(f"PRAGMA user_version={int(ver)}")
                self.conn.execute("COMMIT")
            except Exception:
                self.conn.execute("ROLLBACK")
                raise
            cur = ver

    def _migrate(self) -> None:
        """给旧库补列（SQLite 的 CREATE TABLE IF NOT EXISTS 不会改已有表）。"""
        want = {
            "project": {"tone": "TEXT DEFAULT '{}'", "platform": "TEXT DEFAULT 'fanqie'"},
            "chapter": {"volume_no": "INTEGER DEFAULT 0"},
            "character": {"arc": "TEXT DEFAULT ''", "secret_from": "INTEGER DEFAULT 0",
                          "disclosures": "TEXT DEFAULT '[]'"},
        }
        for table, cols in want.items():
            have = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for col, decl in cols.items():
                if col not in have:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    # ---- 基础 ----
    def q(self, sql: str, args: Iterable = ()) -> list[sqlite3.Row]:
        return list(self.conn.execute(sql, tuple(args)))

    def one(self, sql: str, args: Iterable = ()) -> sqlite3.Row | None:
        cur = self.conn.execute(sql, tuple(args))
        return cur.fetchone()

    def val(self, sql: str, args: Iterable = (), default=None):
        row = self.one(sql, args)
        if row is None:
            return default
        return row[0]

    def ex(self, sql: str, args: Iterable = ()) -> int:
        cur = self.conn.execute(sql, tuple(args))
        return cur.lastrowid

    def exmany(self, sql: str, rows: Iterable[Iterable]) -> None:
        self.conn.executemany(sql, [tuple(r) for r in rows])

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    @contextlib.contextmanager
    def transaction(self):
        """在单个 SQLite 事务（支持嵌套 SAVEPOINT）中执行多步变更，异常时原子回滚。"""
        if self.conn.in_transaction:
            sp = f"sp_{int(time.time() * 1000000) & 0xFFFFFFFF}"
            self.conn.execute(f"SAVEPOINT {sp}")
            try:
                yield
                self.conn.execute(f"RELEASE SAVEPOINT {sp}")
            except Exception:
                self.conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                self.conn.execute(f"RELEASE SAVEPOINT {sp}")
                raise
        else:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def close(self) -> None:
        try:
            self.conn.commit()
            self.conn.close()
        except Exception:
            pass

    def log(self, pid: int, action: str, detail: str = "") -> None:
        self.ex("INSERT INTO run_log(project_id, action, detail, created_at) VALUES(?,?,?,?)",
                (pid, action, detail, now()))

    # ---- 项目 ----
    def project(self, slug: str):
        return self.one("SELECT * FROM project WHERE slug=?", (slug,))

    def projects(self):
        return self.q("SELECT * FROM project ORDER BY id")

    def create_project(self, slug: str, title: str, **kw) -> int:
        pid = self.ex(
            """INSERT INTO project(slug,title,genre,premise,style,pov,target_words,tone,platform,meta,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (slug, title, kw.get("genre", ""), kw.get("premise", ""), kw.get("style", ""),
             kw.get("pov", "第三人称限知"), int(kw.get("target_words", 3000)),
             json.dumps(kw.get("tone", {}) or {}, ensure_ascii=False),
             kw.get("platform", "fanqie"),
             json.dumps(kw.get("meta", {}), ensure_ascii=False), now(), now()))
        self.commit()
        return pid

    def touch_project(self, pid: int) -> None:
        self.ex("UPDATE project SET updated_at=? WHERE id=?", (now(), pid))

    # ---- JSON 小工具 ----
    @staticmethod
    def jloads(text: Any, default=None):
        if not text:
            return default if default is not None else {}
        if isinstance(text, (dict, list)):
            return text
        try:
            return json.loads(text)
        except Exception:
            return default if default is not None else {}

    @staticmethod
    def jdumps(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False)
