"""书籍专属规则配置（取代散落在 scorer / cli 里按 slug 写死的逻辑）。

每本书可在 `设定/<slug>/rules.json` 里声明自己的质检规则；没有该文件时走通用默认
（不卡字数、不套用任何角色/反派/剧透规则）。示例见 `examples/rules.example.json`。

rules.json 字段（均可省略）：
{
  "min_cn_chars": 3000,            // 单章纯汉字下限，null/缺省 = 不检查
  "max_cn_chars": 5200,            // 单章纯汉字上限，null/缺省 = 不检查
  "length_hint": "3150-4400",      // 超长时提示的目标区间
  "protagonist": "主角名",          // 用于“前半章主动性”检查；缺省 = 不检查
  "persona_ooc_rules": [           // 角色 OOC 禁区：name 出现且 pattern 命中则扣分
    {"name": "角色", "desc": "人设说明", "pattern": "正则"}
  ],
  "antagonist_names": ["反派A"],   // 高频出场却无博弈筹码词时扣分
  "spoiler_locks": {"pattern": "正则", "until_chapter": 100},  // 此章号之前出现即否决
  "compliance_hint": "命中红线词时的修改提示",
  "sys_cliche_pattern": "正则",     // 本书要避免的套路化桥段/老梗
  "tactic_groups": {"套路名": "正则"},  // 套路冷却期检查
  "v1_reference_dir": "备份/xxx",   // 旧稿目录，用于防浅层洗稿比对（ch0001_draft.md 命名）
  "strict_four_checks": false,      // apply 时是否强制核验“四大必查”原文证据
  "metric_rules": {                 // 数值台账规则：monotonic=只增不减，max_step=单章最大变化
    "境界层数": {"monotonic": true, "max_step": 3}
  }
}
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

RULES_FILE = "rules.json"


@dataclass
class BookProfile:
    slug: str = ""
    min_cn_chars: int | None = None
    max_cn_chars: int | None = None
    length_hint: str = ""
    protagonist: str = ""
    persona_ooc_rules: list[tuple[str, str, re.Pattern[str]]] = field(default_factory=list)
    antagonist_names: tuple[str, ...] = ()
    spoiler_pattern: re.Pattern[str] | None = None
    spoiler_until: int = 0
    compliance_hint: str = ""
    sys_cliche: re.Pattern[str] | None = None
    tactic_groups: dict[str, re.Pattern[str]] = field(default_factory=dict)
    v1_reference_dir: str = ""
    strict_four_checks: bool = False
    metric_rules: dict[str, dict] = field(default_factory=dict)
    banned_words: tuple[str, ...] = ()
    name_typos: dict[str, str] = field(default_factory=dict)
    tracked_items: tuple[str, ...] = ()
    rank_scale: tuple[str, ...] = ()


def rules_path(slug: str) -> Path:
    return Path("设定") / slug / RULES_FILE


def _rx(pat: Any) -> re.Pattern[str] | None:
    if not pat or not isinstance(pat, str):
        return None
    try:
        return re.compile(pat)
    except re.error as e:
        raise ValueError(f"rules.json 中的正则无效：{pat!r}（{e}）") from e


def _int_or_none(v: Any) -> int | None:
    try:
        return int(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


def parse_profile(slug: str, data: dict[str, Any]) -> BookProfile:
    p = BookProfile(slug=slug)
    p.min_cn_chars = _int_or_none(data.get("min_cn_chars"))
    p.max_cn_chars = _int_or_none(data.get("max_cn_chars"))
    p.length_hint = str(data.get("length_hint") or "")
    p.protagonist = str(data.get("protagonist") or "")
    for item in data.get("persona_ooc_rules") or []:
        rx = _rx(item.get("pattern"))
        if item.get("name") and rx:
            p.persona_ooc_rules.append((str(item["name"]), str(item.get("desc") or ""), rx))
    p.antagonist_names = tuple(str(x) for x in data.get("antagonist_names") or [])
    sl = data.get("spoiler_locks") or {}
    p.spoiler_pattern = _rx(sl.get("pattern"))
    p.spoiler_until = int(sl.get("until_chapter") or 0)
    p.compliance_hint = str(data.get("compliance_hint") or "")
    p.sys_cliche = _rx(data.get("sys_cliche_pattern"))
    for name, pat in (data.get("tactic_groups") or {}).items():
        rx = _rx(pat)
        if rx:
            p.tactic_groups[str(name)] = rx
    p.v1_reference_dir = str(data.get("v1_reference_dir") or "")
    p.strict_four_checks = bool(data.get("strict_four_checks", False))
    mr = data.get("metric_rules") or {}
    if isinstance(mr, dict):
        p.metric_rules = {str(k): dict(v) for k, v in mr.items() if isinstance(v, dict)}
    p.banned_words = tuple(str(x).strip() for x in (data.get("banned_words") or []) if str(x).strip())
    nt = data.get("name_typos") or {}
    if isinstance(nt, dict):
        p.name_typos = {str(k): str(v) for k, v in nt.items() if str(k).strip()}
    p.tracked_items = tuple(str(x).strip() for x in (data.get("tracked_items") or []) if str(x).strip())
    p.rank_scale = tuple(str(x).strip() for x in (data.get("rank_scale") or []) if str(x).strip())
    return p


def load_profile(slug: str | None) -> BookProfile:
    """读取 设定/<slug>/rules.json；不存在或解析失败时返回通用默认。"""
    slug = slug or ""
    path = rules_path(slug)
    if not slug or not path.exists():
        return BookProfile(slug=slug)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"{path} 解析失败：{e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} 顶层必须是 JSON 对象")
    return parse_profile(slug, data)


def load_v1_reference(profile: BookProfile, no: int) -> str:
    """按 profile.v1_reference_dir 查找第 no 章旧稿，用于拦截浅层伪洗稿。"""
    if not profile.v1_reference_dir or not no:
        return ""
    root = Path(profile.v1_reference_dir)
    if not root.exists():
        return ""
    for p in root.rglob(f"ch{no:04d}_draft.md"):
        try:
            return p.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001
            return ""
    return ""
