"""文本工具：中文分词（二元切分）、字数统计、JSON 抽取。"""
from __future__ import annotations

import json
import re
import unicodedata

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")
ASCII_RE = re.compile(r"[A-Za-z][A-Za-z0-9_'-]*|\d+(?:\.\d+)?")


def clean(text: str) -> str:
    """去掉模型爱加的包装：markdown 围栏、章节标记、多余空白。"""
    if not text:
        return ""
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t.strip())
    t = re.sub(r"\s*```$", "", t.strip())
    t = re.sub(r"^\s*#*\s*(第[零一二三四五六七八九十百千\d]+[章回][^\n]{0,40})\s*\n+", "", t, count=1)
    t = t.replace("\u3000", " ")
    t = re.sub(r"[ \t]+\n", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def word_count(text: str) -> int:
    """中文按字计，英文按词计。"""
    if not text:
        return 0
    cn = len(CJK_RE.findall(text))
    cn = sum(len(m) for m in CJK_RE.findall(text))
    en = len(ASCII_RE.findall(text))
    # 标点等忽略
    return cn + en


def _runs(text: str) -> list[str]:
    return CJK_RE.findall(text)


def index_tokens(text: str, budget: int = 4000) -> str:
    """为检索建索引：中文切二元组（bigram），英文按词。"""
    if not text:
        return ""
    toks: list[str] = []
    for run in _runs(text):
        if len(run) == 1:
            toks.append(run)
        else:
            toks.extend(run[i:i + 2] for i in range(len(run) - 1))
        if len(toks) >= budget:
            break
    for w in ASCII_RE.findall(text):
        toks.append(w.lower())
        if len(toks) >= budget:
            break
    return " ".join(toks[:budget])


def query_tokens(text: str, limit: int = 24) -> list[str]:
    if not text:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for run in _runs(text):
        grams = [run] if len(run) <= 2 else [run[i:i + 2] for i in range(len(run) - 1)]
        for g in grams:
            if g not in seen:
                seen.add(g)
                out.append(g)
    for w in ASCII_RE.findall(text):
        w = w.lower()
        if w not in seen:
            seen.add(w)
            out.append(w)
    return out[:limit]


def fts_query(text: str, limit: int = 24) -> str:
    toks = query_tokens(text, limit)
    if not toks:
        return ""
    escaped = []
    for t in toks:
        t = t.replace('"', '""')
        escaped.append(f'"{t}"')
    return " OR ".join(escaped)


def extract_json(text: str):
    """从模型输出里抠出第一个完整 JSON 对象/数组，容忍代码围栏与尾随逗号。"""
    if not text:
        raise ValueError("空输出，无法解析 JSON")
    t = text.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=-1)
    if start < 0:
        raise ValueError("输出中找不到 JSON")
    # 逐字符扫描，找到配对的收尾括号（跳过字符串内部）
    depth = 0
    in_str = False
    esc = False
    end = -1
    for i in range(start, len(t)):
        ch = t[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    raw = t[start:end] if end > 0 else t[start:]
    for candidate in (raw, _fix_json(raw)):
        try:
            return json.loads(candidate)
        except Exception:
            continue
    raise ValueError(f"JSON 解析失败：{raw[:200]}")


def _fix_json(s: str) -> str:
    s = re.sub(r",\s*([}\]])", r"\1", s)
    s = re.sub(r"//[^\n]*", "", s)
    return s


def truncate(text: str, limit: int, tail: str = "…") -> str:
    if not text:
        return ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + tail


def h1(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()
