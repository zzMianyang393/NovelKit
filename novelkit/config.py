"""配置：config.json + 环境变量覆盖。"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
STATE_PATH = ROOT / "data" / "state.json"

DEFAULTS = {
    "llm": {
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "api_key_env": "NOVEL_API_KEY",
        "model": "deepseek-chat",
        "extract_model": "",
        "temperature": 0.92,
        "extract_temperature": 0.25,
        "max_tokens": 8000,
        "timeout": 300,
        "json_mode": True,
    },
    "writing": {
        "context_chars": 16000,
        "recent_summaries": 6,
        "retrieve_k": 6,
        "target_words": 3000,
        "critique": True,
        "auto_revise": True,
        "arc_size": 10,
        "global_every": 5,
        "save_chapter_files": True,
        # 低于下限视为不合格（番茄单章最低 1000 字才可发布）
        "min_words_ratio": 0.8,
        "max_words_ratio": 1.25,
    },
    "platform": {
        "name": "fanqie",
        "display": "番茄小说",
        "min_chapter_words": 1000,
        "max_chapter_words": 50000,
        "sweet_spot": [2400, 3200],
        "daily_target_words": 6000,
        "chapters_per_day": 2,
        "recommend_threshold_words": 80000,
        "volume_size": 100,
    },
    "paths": {
        "db": "data/novel.db",
        "chapters": "chapters",
        "exports": "exports",
        "library": "文库",
    },
    "active_project": "",
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Path | None = None) -> dict:
    p = Path(path or CONFIG_PATH)
    raw = {}
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8") or "{}")
        except Exception:
            raw = {}
    cfg = _deep_merge(DEFAULTS, raw)
    # 环境变量优先
    key = cfg["llm"].get("api_key") or ""
    env_name = cfg["llm"].get("api_key_env") or ""
    if env_name and os.environ.get(env_name):
        key = os.environ[env_name]
    cfg["llm"]["api_key"] = key
    if os.environ.get("NOVEL_BASE_URL"):
        cfg["llm"]["base_url"] = os.environ["NOVEL_BASE_URL"]
    if os.environ.get("NOVEL_MODEL"):
        cfg["llm"]["model"] = os.environ["NOVEL_MODEL"]
    if os.environ.get("NOVEL_PROVIDER"):
        cfg["llm"]["provider"] = os.environ["NOVEL_PROVIDER"]
    return cfg


def save_config(cfg: dict, path: Path | None = None) -> None:
    p = Path(path or CONFIG_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    clean = copy.deepcopy(cfg)
    # 不把密钥写进项目文件
    if clean.get("llm", {}).get("api_key") and clean["llm"].get("api_key_env"):
        clean["llm"]["api_key"] = ""
    p.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")


def path_of(cfg: dict, key: str) -> Path:
    rel = cfg.get("paths", {}).get(key, key)
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p


def read_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8") or "{}")
        except Exception:
            return {}
    return {}


def write_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def active_slug(cfg: dict, override: str = "") -> str:
    if override:
        return override
    if cfg.get("active_project"):
        return cfg["active_project"]
    st = read_state()
    return st.get("active_project", "")
