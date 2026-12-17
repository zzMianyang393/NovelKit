"""Append-only study evidence; only an active, reviewed projection feeds live memory."""
from __future__ import annotations

from contextlib import contextmanager
import json

from .workflow import digest


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def install(db):
    # Caller handles transactions. The old study/recall_mode tables are never rewritten.
    for sql in (
        "CREATE TABLE IF NOT EXISTS study_quality_meta (id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER NOT NULL, legacy_until INTEGER)",
        """CREATE TABLE IF NOT EXISTS study_candidate (
            id TEXT PRIMARY KEY, unit INTEGER NOT NULL, epoch INTEGER NOT NULL,
            origin TEXT NOT NULL, basis TEXT NOT NULL, report TEXT NOT NULL,
            author TEXT NOT NULL, prompt_chars INTEGER NOT NULL, recall INTEGER NOT NULL,
            source_version TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE IF NOT EXISTS study_audit (
            candidate_id TEXT PRIMARY KEY REFERENCES study_candidate(id), audit_id TEXT NOT NULL,
            reviewer TEXT NOT NULL, decision TEXT NOT NULL, report TEXT NOT NULL,
            prompt_chars INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE IF NOT EXISTS study_formal (
            unit INTEGER PRIMARY KEY, candidate_id TEXT UNIQUE NOT NULL REFERENCES study_candidate(id))""",
        """CREATE TABLE IF NOT EXISTS study_invalidation (
            epoch INTEGER PRIMARY KEY, start_unit INTEGER NOT NULL, reason TEXT NOT NULL,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
        """CREATE TABLE IF NOT EXISTS study_rebuild (
            unit INTEGER PRIMARY KEY, source_id TEXT NOT NULL, source_kind TEXT NOT NULL)""",
        """CREATE TABLE IF NOT EXISTS study_derived_archive (
            epoch INTEGER NOT NULL, kind TEXT NOT NULL, identity TEXT NOT NULL,
            value TEXT NOT NULL, PRIMARY KEY (epoch, kind, identity))""",
        "CREATE INDEX IF NOT EXISTS study_candidate_unit ON study_candidate(unit,epoch)",
    ):
        db.execute(sql)
    db.execute("INSERT OR IGNORE INTO study_quality_meta VALUES(1,0,NULL)")
    # Refuse legacy writers after first upgrade; otherwise an older WorkBuddy
    # process could silently add an unaudited row outside the new projection.
    for table in ('study','recall_mode'):
        for verb in ('INSERT','UPDATE','DELETE'):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS study_legacy_{table}_{verb.lower()}
                BEFORE {verb} ON {table}
                BEGIN SELECT RAISE(ABORT,'legacy study frozen; use upgraded NovelKit'); END""")


def clock(db):
    return db.execute("SELECT epoch,legacy_until FROM study_quality_meta WHERE id=1").fetchone()


@contextmanager
def atomic(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def source(db, unit):
    row = db.execute("SELECT source_id,source_kind FROM study_rebuild WHERE unit=?", (unit,)).fetchone()
    if not row:
        return None
    key, kind = row
    if kind == 'formal':
        original = db.execute("SELECT report FROM study_candidate WHERE id=? AND unit=?", (key, unit)).fetchone()
    else:
        original = db.execute("SELECT report FROM study WHERE report_id=? AND unit=?", (key, unit)).fetchone()
    if not original:
        raise ValueError("待复建报告的历史来源缺失")
    report = json.loads(original[0])
    # The old report is never used as previous/memory or as a generation instruction.
    # Its claims are re-bound to a fresh packet and vetted directly against the source.
    return key, report


def attempt(db, unit, epoch):
    return db.execute("SELECT COUNT(*) FROM study_candidate WHERE unit=? AND epoch=?", (unit, epoch)).fetchone()[0]


def pending(db, unit, epoch):
    row = db.execute("""SELECT c.id,c.report,c.author,c.basis,c.recall,c.origin,c.source_version
        FROM study_candidate c LEFT JOIN study_audit a ON c.id=a.candidate_id
        WHERE c.unit=? AND c.epoch=? AND a.candidate_id IS NULL""", (unit, epoch)).fetchone()
    if row:
        key, raw, author, basis, recall, origin, source_version = row
        return dict(id=key, report=json.loads(raw), author=author, basis=basis, recall=bool(recall),
                    origin=origin, source_version=source_version)
    return None


def save_candidate(db, unit, epoch, report, author, prompt_chars, recall, *, origin='generated', source_version=None):
    if clock(db)[0] != epoch or pending(db, unit, epoch):
        raise ValueError("候选请求已失效或已有候选稿待审")
    key = digest([epoch, unit, attempt(db, unit, epoch), report, author, origin, source_version])
    db.execute("""INSERT INTO study_candidate
        (id,unit,epoch,origin,basis,report,author,prompt_chars,recall,source_version)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (key, unit, epoch, origin, report['basis'], packed(report), author, prompt_chars, int(recall), source_version))
    return key


def save_audit(db, unit, epoch, candidate_id, review, reviewer, prompt_chars):
    p = pending(db, unit, epoch)
    if clock(db)[0] != epoch or not p or p['id'] != candidate_id:
        raise ValueError("审核请求已失效；不能审核或提升旧候选")
    decision = review['decision']
    if decision not in ('pass', 'revise'):
        raise ValueError("审核决定无效")
    db.execute("""INSERT INTO study_audit(candidate_id,audit_id,reviewer,decision,report,prompt_chars)
        VALUES(?,?,?,?,?,?)""", (candidate_id, digest(review), reviewer, decision, packed(review), prompt_chars))
    if decision == 'pass':
        db.execute("INSERT INTO study_formal VALUES(?,?)", (unit, candidate_id))
        db.execute("DELETE FROM study_rebuild WHERE unit=?", (unit,))
    return decision


def exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def invalidate(db, start, reason):
    """Called in a write transaction, after validating start against the active prefix."""
    old_epoch, boundary = clock(db)
    epoch = old_epoch + 1
    # Preserve the last active version of each affected unit. Unaffected legacy and
    # reviewed rows remain usable, and no candidate is deleted.
    db.execute("""INSERT OR REPLACE INTO study_rebuild
        SELECT unit,report_id,'legacy' FROM study WHERE unit>=? AND (? IS NULL OR unit<=?)""",
        (start, boundary, boundary))
    db.execute("""INSERT OR REPLACE INTO study_rebuild
        SELECT unit,candidate_id,'formal' FROM study_formal WHERE unit>=?""", (start,))
    db.execute("DELETE FROM study_formal WHERE unit>=?", (start,))
    db.execute("UPDATE study_quality_meta SET epoch=?,legacy_until=? WHERE id=1",
               (epoch, min(start-1, boundary) if boundary is not None else start-1))
    db.execute("INSERT INTO study_invalidation(epoch,start_unit,reason) VALUES(?,?,?)", (epoch, start, reason))
    archived = {}
    # Phase state is cumulative. Synthesis only uses the specified unit range.
    for kind, key, column in (('phase_review', 'end_unit', 'end_unit'), ('synthesis', 'basis', 'end_unit')):
        if not exists(db, kind):
            continue
        cur = db.execute(f"SELECT * FROM {kind} WHERE {column}>=?", (start,))
        fields = [x[0] for x in cur.description]
        rows = [dict(zip(fields, value)) for value in cur]
        db.executemany("INSERT INTO study_derived_archive VALUES(?,?,?,?)",
                       [(epoch, kind, str(row[key]), packed(row)) for row in rows])
        db.execute(f"DELETE FROM {kind} WHERE {column}>=?", (start,))
        archived[kind] = len(rows)
    return dict(status='quarantined', epoch=epoch, from_unit=start,
                queued_units=db.execute("SELECT COUNT(*) FROM study_rebuild").fetchone()[0], archived=archived)


def status(db):
    epoch, boundary = clock(db)
    sql = "SELECT COUNT(*) FROM study" + (" WHERE unit<=?" if boundary is not None else "")
    legacy = db.execute(sql, (boundary,) if boundary is not None else ()).fetchone()[0]
    formal = db.execute("SELECT COUNT(*) FROM study_formal").fetchone()[0]
    queued = db.execute("SELECT COUNT(*) FROM study_rebuild").fetchone()[0]
    return dict(study_epoch=epoch, legacy_unreviewed_units=legacy, formally_reviewed_units=formal,
                rebuild_queue_units=queued)


def history(db, unit):
    legacy = db.execute("SELECT report,report_id,evaluator FROM study WHERE unit=?", (unit,)).fetchone()
    _, boundary = clock(db)
    rows = db.execute("""SELECT c.id,c.epoch,c.author,c.origin,c.source_version,c.report,a.reviewer,a.decision,a.report,f.unit
        FROM study_candidate c
        LEFT JOIN study_audit a ON a.candidate_id=c.id
        LEFT JOIN study_formal f ON f.candidate_id=c.id WHERE c.unit=? ORDER BY c.rowid""", (unit,))
    return dict(unit=unit,
        legacy=None if not legacy else dict(report=json.loads(legacy[0]), version_id=legacy[1], author=legacy[2],
            status='legacy_unreviewed' if boundary is None or unit<=boundary else 'quarantined'),
        versions=[dict(version_id=x[0],epoch=x[1],author=x[2],origin=x[3],source_version=x[4],candidate=json.loads(x[5]),
                       reviewer=x[6],decision=x[7],review=json.loads(x[8]) if x[8] else None,active=x[9] is not None) for x in rows],
        invalidations=[dict(epoch=e, from_unit=i,reason=r) for e,i,r in db.execute(
            "SELECT epoch,start_unit,reason FROM study_invalidation WHERE start_unit<=? ORDER BY epoch", (unit,))])


def feedback(db, unit, epoch, ordinal):
    if not ordinal:
        return None
    row=db.execute("""SELECT a.report FROM study_candidate c JOIN study_audit a ON a.candidate_id=c.id
        WHERE c.unit=? AND c.epoch=? ORDER BY c.rowid LIMIT 1 OFFSET ?""",
        (unit,epoch,ordinal-1)).fetchone()
    if not row:return None
    a=json.loads(row[0])
    return [dict(target=x['target'],repair=x['repair']) for section in ('factual','creative')
            for x in a[section]['checks'] if x['repair']][:12]


def assert_history(db, history):
    """Resists stale phase/synthesis submissions after a concurrent invalidation."""
    _, cutoff=clock(db)
    legacy=list(db.execute("SELECT report_id FROM study WHERE unit<=? ORDER BY unit",
                           (cutoff if cutoff is not None else len(history),)))
    reports=[x[0] for x in legacy]
    if len(reports)<len(history):
        for (raw,) in db.execute("""SELECT c.report FROM study_formal f JOIN study_candidate c
                                     ON c.id=f.candidate_id ORDER BY f.unit"""):
            reports.append(digest(json.loads(raw)))
            if len(reports)==len(history):break
    if [digest(r) for r in history]!=reports[:len(history)]:
        raise ValueError("派生报告依赖已失效；重新读取有效研读版本")
