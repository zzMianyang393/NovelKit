-- NovelKit 长期记忆库结构
-- 设计原则：每类记忆独立成表，可单独查询/回滚/重建；正文与档案分离。

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS project (
    id            INTEGER PRIMARY KEY,
    slug          TEXT UNIQUE NOT NULL,
    title         TEXT NOT NULL,
    genre         TEXT DEFAULT '',
    premise       TEXT DEFAULT '',
    style         TEXT DEFAULT '',
    pov           TEXT DEFAULT '第三人称限知',
    target_words  INTEGER DEFAULT 3000,
    tone          TEXT DEFAULT '{}',          -- 文风/幽默度/梗的用法/禁写项
    platform      TEXT DEFAULT 'fanqie',      -- 目标发布平台：fanqie / qidian / other
    meta          TEXT DEFAULT '{}',
    created_at    TEXT DEFAULT '',
    updated_at    TEXT DEFAULT ''
);

-- 卷：长篇按卷管理，便于平台分卷与节奏控制
CREATE TABLE IF NOT EXISTS volume (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL,
    no          INTEGER NOT NULL,
    title       TEXT DEFAULT '',
    theme       TEXT DEFAULT '',
    from_ch     INTEGER DEFAULT 0,
    to_ch       INTEGER DEFAULT 0,
    synopsis    TEXT DEFAULT '',
    status      TEXT DEFAULT 'planned',
    updated_at  TEXT DEFAULT '',
    UNIQUE(project_id, no)
);

CREATE TABLE IF NOT EXISTS chapter (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL,
    no          INTEGER NOT NULL,
    title       TEXT DEFAULT '',
    status      TEXT DEFAULT 'planned',      -- planned / drafted / final
    arc         TEXT DEFAULT '',
    volume_no   INTEGER DEFAULT 0,
    outline     TEXT DEFAULT '{}',           -- goal/conflict/turn/hook/characters/threads/content
    text        TEXT DEFAULT '',
    summary     TEXT DEFAULT '',
    beats       TEXT DEFAULT '[]',
    hook        TEXT DEFAULT '',
    word_count  INTEGER DEFAULT 0,
    created_at  TEXT DEFAULT '',
    updated_at  TEXT DEFAULT '',
    UNIQUE(project_id, no)
);

-- 人物档案：长期稳定的静态信息
CREATE TABLE IF NOT EXISTS character (
    id            INTEGER PRIMARY KEY,
    project_id    INTEGER NOT NULL,
    name          TEXT NOT NULL,
    aliases       TEXT DEFAULT '',
    role          TEXT DEFAULT '',
    status        TEXT DEFAULT 'active',     -- active / missing / dead / sealed
    appearance    TEXT DEFAULT '',
    personality   TEXT DEFAULT '',
    background    TEXT DEFAULT '',
    disclosures   TEXT DEFAULT '[]',          -- 分阶段公开的人物字段，不到章号不进入写作包
    goal          TEXT DEFAULT '',
    secret        TEXT DEFAULT '',
    speech        TEXT DEFAULT '',
    notes         TEXT DEFAULT '',
    first_chapter INTEGER DEFAULT 0,
    last_chapter  INTEGER DEFAULT 0,
    importance    INTEGER DEFAULT 3,
    updated_at    TEXT DEFAULT '',
    UNIQUE(project_id, name)
);

-- 人物状态快照：逐章变化，可回滚
CREATE TABLE IF NOT EXISTS character_state (
    id           INTEGER PRIMARY KEY,
    project_id   INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    chapter_no   INTEGER NOT NULL,
    location     TEXT DEFAULT '',
    condition    TEXT DEFAULT '',
    goal         TEXT DEFAULT '',
    knowledge    TEXT DEFAULT '',
    note         TEXT DEFAULT '',
    created_at   TEXT DEFAULT '',
    UNIQUE(character_id, chapter_no)
);

CREATE TABLE IF NOT EXISTS relation (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL,
    a_id       INTEGER NOT NULL,
    b_id       INTEGER NOT NULL,
    kind       TEXT DEFAULT '',
    strength   INTEGER DEFAULT 5,
    note       TEXT DEFAULT '',
    chapter_no INTEGER DEFAULT 0,
    UNIQUE(project_id, a_id, b_id, kind)
);

-- 世界观条目：地点/势力/物品/规则/概念
CREATE TABLE IF NOT EXISTS world_entry (
    id            INTEGER PRIMARY KEY,
    project_id    INTEGER NOT NULL,
    category      TEXT DEFAULT 'concept',
    name          TEXT NOT NULL,
    aliases       TEXT DEFAULT '',
    detail        TEXT DEFAULT '',
    rules         TEXT DEFAULT '',
    importance    INTEGER DEFAULT 3,
    first_chapter INTEGER DEFAULT 0,
    updated_at    TEXT DEFAULT '',
    UNIQUE(project_id, name)
);

CREATE TABLE IF NOT EXISTS timeline_event (
    id           INTEGER PRIMARY KEY,
    project_id   INTEGER NOT NULL,
    chapter_no   INTEGER NOT NULL,
    seq          INTEGER DEFAULT 0,
    story_time   TEXT DEFAULT '',
    title        TEXT NOT NULL,
    detail       TEXT DEFAULT '',
    participants TEXT DEFAULT '',
    location     TEXT DEFAULT '',
    thread       TEXT DEFAULT '',
    importance   INTEGER DEFAULT 3,
    created_at   TEXT DEFAULT ''
);

-- 伏笔台账
CREATE TABLE IF NOT EXISTS foreshadow (
    id              INTEGER PRIMARY KEY,
    project_id      INTEGER NOT NULL,
    code            TEXT NOT NULL,
    title           TEXT NOT NULL,
    detail          TEXT DEFAULT '',
    planted_chapter INTEGER DEFAULT 0,
    planned_payoff  INTEGER DEFAULT 0,
    status          TEXT DEFAULT 'open',    -- open / reinforced / resolved / abandoned
    clues           TEXT DEFAULT '[]',
    payoff_chapter  INTEGER DEFAULT 0,
    payoff_note     TEXT DEFAULT '',
    importance      INTEGER DEFAULT 3,
    updated_at      TEXT DEFAULT '',
    UNIQUE(project_id, code)
);

-- 多层摘要：chapter 级不存这里（存 chapter.summary），此处存 arc / global / plan
CREATE TABLE IF NOT EXISTS summary (
    id          INTEGER PRIMARY KEY,
    project_id  INTEGER NOT NULL,
    level       TEXT NOT NULL,             -- arc / global / plan
    key         TEXT NOT NULL,
    content     TEXT DEFAULT '',
    covers_from INTEGER DEFAULT 0,
    covers_to   INTEGER DEFAULT 0,
    updated_at  TEXT DEFAULT '',
    UNIQUE(project_id, level, key)
);

-- 检索分块（正文/摘要/档案的统一检索面）
CREATE TABLE IF NOT EXISTS chunk (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL,
    kind       TEXT NOT NULL,              -- chapter / summary / character / world / event / foreshadow
    ref_id     INTEGER DEFAULT 0,
    chapter_no INTEGER DEFAULT 0,
    label      TEXT DEFAULT '',
    text       TEXT DEFAULT '',
    tokens     TEXT DEFAULT ''
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(tokens);

-- 一致性问题台账
CREATE TABLE IF NOT EXISTS flag (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL,
    chapter_no INTEGER DEFAULT 0,
    severity   TEXT DEFAULT 'mid',
    kind       TEXT DEFAULT '',
    message    TEXT DEFAULT '',
    evidence   TEXT DEFAULT '',
    fix        TEXT DEFAULT '',
    resolved   INTEGER DEFAULT 0,
    created_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS run_log (
    id         INTEGER PRIMARY KEY,
    project_id INTEGER DEFAULT 0,
    action     TEXT DEFAULT '',
    detail     TEXT DEFAULT '',
    created_at TEXT DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_chapter_no ON chapter(project_id, no);
CREATE INDEX IF NOT EXISTS idx_event_ch ON timeline_event(project_id, chapter_no);
CREATE INDEX IF NOT EXISTS idx_chunk_kind ON chunk(project_id, kind, ref_id);
CREATE INDEX IF NOT EXISTS idx_state_ch ON character_state(project_id, chapter_no);
