"""对选中的正文做本地复读与引文检查。只有显式选择朱雀时才联网。"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from os.path import commonprefix

from .craft import lint_text
from .db import text_digest
from .textutil import CJK_RE, clean, truncate, word_count


@dataclass
class Chapter:
    no: int | None
    title: str
    body: str

    def __post_init__(self):
        self.body = clean(self.body)
        if not word_count(self.body) or re.fullmatch(r"#+\s*第[零一二三四五六七八九十百千\d]+[章回][^\n]*", self.body):
            raise ValueError(f"{self.title} 没有可检测的正文。")


def _paragraphs(text):
    return [p.strip() for p in text.splitlines() if p.strip()]


def _han(text):
    return sum(map(len, CJK_RE.findall(text)))


def _seeds(paragraphs, width):
    for no, pno, line in paragraphs:
        for i in range(len(line) - width + 1):
            if CJK_RE.match(line[i]):
                yield line[i:i + width], no, pno, line, i


def _longest_run(numbers):
    best = run = 0
    prev = None
    for n in sorted(set(numbers)):
        run = run + 1 if prev is not None and n == prev + 1 else 1
        best = max(best, run)
        prev = n
    return best


_ACTION = re.compile(
    r"轻轻|一[摸拍晃颤僵抖震惊笑]|[说问喊笑哭叹擦挽摇抬愣盯咽眨揉捏攥挥推搓瞪瞥伸吐拍敲拎躲]"
    r"|[眼眉脸嘴手头][里中角上边底间前后皮尖色心发顶颈]|[眼热]泪"
)


def _overlap(a, b):
    if a in b or b in a:
        return True
    n = min(len(a), len(b))
    return any(a.endswith(b[:i]) or b.endswith(a[:i]) for i in range(max(6, n - 2), n))


def _repeats(paragraphs, width, *, nearby=False, limit=20):
    """先计数，再给重复片段记录位置。只在段内延长匹配，保留标点，不拼接断句。"""
    counts = Counter(key for key, *_ in _seeds(paragraphs, width))
    groups = defaultdict(list)
    for key, no, pno, line, i in _seeds(paragraphs, width):
        if counts[key] > 1:
            groups[key].append((no, pno, line, i))
    candidates = {}
    for matches in groups.values():
        numbers = [m[0] for m in matches]
        if nearby:
            if not any(b[1] - a[1] <= 2 for a, b in zip(matches, matches[1:])):
                continue
        elif len(set(numbers)) < 2:
            continue
        left = commonprefix([line[max(0, i - 40):i][::-1] for _, _, line, i in matches])
        right = commonprefix([line[i:i + 60] for _, _, line, i in matches])
        phrase = (left[::-1] + right).strip("，。？！、：；…—")
        if len(phrase) >= 2 and (phrase[0], phrase[-1]) in (("“", "”"), ("《", "》")):
            phrase = phrase[1:-1]
        if phrase.count("“") != phrase.count("”") or phrase.count("《") != phrase.count("》"):
            continue
        if _han(phrase) < width or phrase in candidates:
            continue
        if re.fullmatch(r"[零一二三四五六七八九十百千万亿两]+(?:[上下中极品]+灵石|两银子|文钱)?", phrase):
            continue
        places = [{"chapter": no, "paragraph": pno} for no, pno, _, _ in matches]
        candidates[phrase] = dict(phrase=phrase, count=len(matches), locations=places,
                                  streak=_longest_run(numbers))

    # 较长原句与连续多章复用优先。压掉同一原句的重叠窗口。
    def priority(item):
        phrase = item["phrase"]
        return (bool(_ACTION.search(phrase)), _han(phrase) * (item["count"] + item["streak"]), len(phrase))

    found = []
    for hit in sorted(candidates.values(), key=priority, reverse=True):
        s = hit["phrase"]
        if any(_overlap(s, f["phrase"]) for f in found):
            continue
        found.append(hit)
        if len(found) == limit:
            break
    return found


def _dialogue(paragraphs):
    groups = defaultdict(list)
    for no, pno, line in paragraphs:
        for quote in re.findall(r"“([^“”]{4,80})[。！？]”", line):
            if _han(quote) >= 4:
                groups[quote].append({"chapter": no, "paragraph": pno})
    return [dict(phrase=q, count=len(loc), locations=loc) for q, loc in groups.items()
            if len({p["chapter"] for p in loc}) >= 3]


_DIGITS = "零一二三四五六七八九"
_NUMBER = r"([一二三四五六七八九十两]{1,3}|\d{1,2})个(?:大字|小字|字|古篆)"
_QUOTE = r"“([^“”\n]{1,100})”"
_AFTER = re.compile(_QUOTE + r"\s*(?:在这|这|那|简简单单)?\s*" + _NUMBER)
_BEFORE = re.compile(r"(?:吐出|说出|写下|喊出|题着)" + _NUMBER + r"[，：]\s*" + _QUOTE)


def _parse_number(s):
    s = s.replace("两", "二")
    if s.isdecimal():
        return int(s)
    if len(s) == 1 and s in _DIGITS:
        return _DIGITS.index(s)
    if re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?", s):
        left, right = s.split("十")
        return 10 * _DIGITS.index(left or "一") + _DIGITS.index(right or "零")
    return None


def _quote_counts(lines):
    """只检查紧挨引文的字数声明，忽略标点。"""
    result = []
    for index, line in enumerate(lines):
        # 铭文等可能单独成段，下一段才有“在这十六个古篆……”。
        following = lines[index + 1] if index + 1 < len(lines) else ""
        for pattern in (_BEFORE, _AFTER):
            for match in pattern.finditer(line + "\n" + following):
                if match.start() >= len(line):
                    break
                number, quote = match.groups() if pattern is _BEFORE else match.groups()[::-1]
                declared = _parse_number(number)
                actual = _han(quote)
                if declared is not None and actual and declared != actual and not re.search(r"\w", CJK_RE.sub("", quote)):
                    result.append(dict(paragraph=index + 1, quote=quote, declared=declared, actual=actual))
    return result


def analyze(chapters: list[Chapter]) -> dict:
    if not chapters:
        raise ValueError("没有可检测的正文。")
    rows, all_paras = [], []
    for ch in chapters:
        lines = _paragraphs(ch.body)
        paras = [(ch.no, i, line) for i, line in enumerate(lines, 1)]
        all_paras.extend(paras)
        sizes = [word_count(p) for p in lines]
        rows.append(dict(
            no=ch.no, title=ch.title,
            text_hash=text_digest(ch.body),
            sha256=hashlib.sha256(ch.body.encode()).hexdigest(),
            words=sum(sizes), paragraphs=len(lines), long_paragraphs=sum(n >= 100 for n in sizes),
            longest_paragraph=sizes.index(max(sizes)) + 1, longest_words=max(sizes),
            lint=lint_text("\n".join(lines))["findings"],
            nearby=_repeats(paras, 6, nearby=True, limit=5), counts=_quote_counts(lines),
        ))
    cross = _repeats(all_paras, 8) if len(rows) > 1 else []
    return {"chapters": rows, "repeats": cross, "dialogue": _dialogue(all_paras)}


def _label(row):
    return f"第{row['no']}章" if row["no"] is not None else "文件"


def _summary(rows):
    paragraphs = sum(r["paragraphs"] for r in rows)
    words = sum(r["words"] for r in rows)
    long = sum(r["long_paragraphs"] for r in rows)
    return f"{words:,} | {paragraphs} | {words/paragraphs:.1f} | {long}（{long/paragraphs:.1%}）"


def _locations(hit, cross):
    def loc(p):
        return (str(p["chapter"]) + "章" if cross else "") + f"第{p['paragraph']}段"
    counts = Counter(loc(p) for p in hit["locations"])
    places = [p if n == 1 else f"{p}×{n}" for p, n in list(counts.items())[:12]]
    if len(counts) > 12:
        places.append("…")
    return "、".join(places)


def _render_zhuque(rows):
    done = [r for r in rows if "zhuque" in r]
    output = ["## 腾讯朱雀 · EdgeOne Makers", "",
              f"成功返回 {len(done)}/{len(rows)} 章。三项占比来自 labels_ratio，不能据此认定作者身份。"
              "分段置信度与全文占比是不同指标。", "",
              "| 章节 | 正文版本 | 人工 | AI | 疑似 AI | Makers 用量（token） |",
              "| --- | --- | ---: | ---: | ---: | ---: |"]
    for row in rows:
        ver = row.get("text_hash") or (row.get("sha256") or "")[:16] or "—"
        z = row.get("zhuque")
        if z is None:
            output.append(f"| {_label(row)} | `{ver}` | {row.get('error', '未请求')} | — | — | — |")
            continue
        tokens = z["tokens"] if z["tokens"] is not None else "未返回"
        output.append(f"| {_label(row)} | `{ver}` | {z['human']:.2%} | {z['ai']:.2%} | {z['suspected']:.2%} | {tokens} |")
    for row in done:
        output.extend(["", f"### {_label(row)} · 分段原文摘录", ""])
        for i, segment in enumerate(row["zhuque"]["segments"], 1):
            label = ("人工", "AI", "疑似 AI")[segment["label"]]
            snippet = truncate(" ".join(segment["text"].split()), 85)
            output.append(f"- 分段 {i} · {label} · 置信度 {segment['conf']:.4f}　{snippet}")
    return output


def compare_reports(before: dict, after: dict) -> list[dict]:
    """对比改稿前后两份检测报告（按章号或顺序配对），记录正文版本与朱雀三项占比变化。"""
    b_rows = before.get("chapters") or []
    a_rows = after.get("chapters") or []
    b_by_no = {r["no"]: r for r in b_rows if r.get("no") is not None}
    diffs: list[dict] = []
    for idx, ar in enumerate(a_rows):
        br = b_by_no.get(ar["no"]) if ar.get("no") is not None else (b_rows[idx] if idx < len(b_rows) else None)
        if not br:
            continue
        b_hash = br.get("text_hash") or (br.get("sha256") or "")[:16]
        a_hash = ar.get("text_hash") or (ar.get("sha256") or "")[:16]
        bz = br.get("zhuque")
        az = ar.get("zhuque")
        entry: dict = {
            "no": ar.get("no"),
            "title": ar.get("title") or br.get("title") or "",
            "before_hash": b_hash,
            "after_hash": a_hash,
            "changed": b_hash != a_hash,
            "words_before": br.get("words", 0),
            "words_after": ar.get("words", 0),
            "words_delta": ar.get("words", 0) - br.get("words", 0),
            "before_zhuque": {k: bz[k] for k in ("human", "ai", "suspected")} if isinstance(bz, dict) else None,
            "after_zhuque": {k: az[k] for k in ("human", "ai", "suspected")} if isinstance(az, dict) else None,
        }
        if isinstance(bz, dict) and isinstance(az, dict):
            entry["delta"] = {
                "human": round(az["human"] - bz["human"], 6),
                "ai": round(az["ai"] - bz["ai"], 6),
                "suspected": round(az["suspected"] - bz["suspected"], 6),
            }
        diffs.append(entry)
    return diffs


def _render_comparison(diffs: list[dict]) -> list[str]:
    if not diffs:
        return []
    out = [
        "## 改稿前后版本对比",
        "",
        "| 章节 | 版本变更 | 字数变化 | 人工（前→后） | AI（前→后） | 疑似 AI（前→后） |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for d in diffs:
        lbl = f"第{d['no']}章" if d.get("no") is not None else (d.get("title") or "文件")
        ver_col = f"`{d['before_hash'][:8]}`→`{d['after_hash'][:8]}`" if d["changed"] else f"`{d['after_hash'][:8]}`(未变)"
        w_col = f"{d['words_before']}→{d['words_after']} ({d['words_delta']:+d})"
        bz, az = d.get("before_zhuque"), d.get("after_zhuque")
        if bz and az:
            dd = d.get("delta") or {}
            h_col = f"{bz['human']:.2%}→{az['human']:.2%} ({dd.get('human', 0):+.2%})"
            a_col = f"{bz['ai']:.2%}→{az['ai']:.2%} ({dd.get('ai', 0):+.2%})"
            s_col = f"{bz['suspected']:.2%}→{az['suspected']:.2%} ({dd.get('suspected', 0):+.2%})"
        else:
            h_col = a_col = s_col = "—"
        out.append(f"| {lbl} | {ver_col} | {w_col} | {h_col} | {a_col} | {s_col} |")
    return out


def _render_side_by_side_quality(rows: list[dict], editorial_reviews: dict) -> list[str]:
    """并排展示朱雀检测与编辑审读意见，各自保留独立证据，不混为一谈。"""
    if not editorial_reviews:
        return []
    out = [
        "## 质量合表：朱雀检测与编辑审读并排对照",
        "",
        "说明：朱雀三项占比仅反映外部检测模型分布，编辑审读仅反映剧情/选择/连贯判断；两类结论分列，各自保留原文证据。",
        "",
        "| 章节 | 正文版本 | 朱雀（人工 / AI / 疑似 AI） | 编辑评分（文风 / AI味） | 核心编辑结论与问题数 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        key = str(row["no"]) if row.get("no") is not None else "file"
        rev = editorial_reviews.get(key) or editorial_reviews.get(row.get("no"))
        if not rev:
            continue
        ver = row.get("text_hash") or (row.get("sha256") or "")[:16] or "—"
        z = row.get("zhuque")
        z_str = f"{z['human']:.2%} / {z['ai']:.2%} / {z['suspected']:.2%}" if isinstance(z, dict) else "未检测"
        st = (rev.get("style") or {}).get("score", "—")
        ai_t = (rev.get("ai_tone") or {}).get("score", "—")
        iss_cnt = len(rev.get("issues") or [])
        ch_cnt = len(rev.get("character_choices") or [])
        rep_cnt = len(rev.get("repetition") or [])
        summary = f"角色选择 {ch_cnt} 项｜重复 {rep_cnt} 项｜问题 {iss_cnt} 项"
        out.append(f"| {_label(row)} | `{ver}` | {z_str} | {st}/10 · {ai_t}/10 | {summary} |")

    for row in rows:
        key = str(row["no"]) if row.get("no") is not None else "file"
        rev = editorial_reviews.get(key) or editorial_reviews.get(row.get("no"))
        if not rev:
            continue
        out.extend(["", f"### {_label(row)} · 独立证据明细", ""])
        z = row.get("zhuque")
        if isinstance(z, dict):
            out.append(
                f"- **朱雀检测证据**（版本 `{row.get('text_hash', '')}`）：人工 {z['human']:.2%} ｜ AI {z['ai']:.2%} ｜ 疑似 AI {z['suspected']:.2%}"
            )
            for idx, seg in enumerate(z.get("segments") or [], 1):
                lbl = ("人工", "AI", "疑似 AI")[seg["label"]]
                out.append(f"  - 朱雀分段 {idx}（{lbl}，置信度 {seg['conf']:.4f}）：{truncate(' '.join(seg['text'].split()), 70)}")
        out.append(f"- **编辑审读证据**（核验版本 `{rev.get('verified_text_hash', rev.get('text_hash', '—'))}`）：")
        for ch_item in rev.get("character_choices") or []:
            ev = f"｜引文：「{ch_item['evidence']}」" if ch_item.get("evidence") else ""
            out.append(f"  - 人物选择·{ch_item['character']}：{ch_item['choice']} -> 后果：{ch_item['consequence']}{ev}")
        for rep_item in rev.get("repetition") or []:
            cno = f"第{rep_item['chapter_no']}章" if rep_item.get("chapter_no") else "前文"
            ev = f"｜引文：「{rep_item['evidence']}」" if rep_item.get("evidence") else ""
            out.append(f"  - 重复前章（{cno}）：{rep_item['detail']}{ev}")
        for con_item in rev.get("continuity_issues") or []:
            ev = f"｜引文：「{con_item['evidence']}」" if con_item.get("evidence") else ""
            out.append(f"  - 连贯问题：{con_item['detail']}{ev}")
        for iss in rev.get("issues") or []:
            ev = f"｜引文：「{iss['evidence']}」" if iss.get("evidence") else ""
            out.append(f"  - [{iss.get('severity', '')}/{iss.get('kind', '')}] {iss.get('message', '')}{ev}")
    return out


def render(report: dict) -> str:
    rows = report["chapters"]
    out = ["# 章节检测报告", ""]
    if any("zhuque" in r or "error" in r for r in rows):
        out += _render_zhuque(rows) + [""]
    else:
        out.extend(["本次仅在本地检查，未向朱雀发送文本。", ""])
    if report.get("comparison"):
        out += _render_comparison(report["comparison"]) + [""]
    if report.get("editorial_reviews"):
        out += _render_side_by_side_quality(rows, report["editorial_reviews"]) + [""]
    out += ["## 本地文风检查", "",
            "以下数据用于定位改稿点，不能换算成人工或 AI 写作比例。段号从正文第一段起算，按非空行计，不含章标题。",
            "", "| 范围 | 字数 | 段数 | 平均段长 | 至少 100 字的段落 |", "| --- | ---: | ---: | ---: | ---: |",
            f"| 共 {len(rows)} 章 | {_summary(rows)} |"]
    if len(rows) > 10:
        for i in range(0, len(rows), 10):
            group = rows[i:i + 10]
            out.append(f"| 第{group[0]['no']}–{group[-1]['no']}章 | {_summary(group)} |")
    if report["dialogue"]:
        out += ["", "## 至少三章出现的整句对白", "",
                "忽略句末的句号、问号和感叹号，检查同一句台词是否在不同场景发挥了不同作用。", ""]
        for hit in report["dialogue"]:
            out.append(f"- “{hit['phrase']}”　{_locations(hit, True)}")
    if len(rows) > 1:
        out += ["", "## 跨章重复措辞", "",
                "列出含至少 8 个汉字的相同片段，优先展示动作和神态，合并相似匹配，最多 20 组。专名和刻意呼应可保留。"]
        for hit in report["repeats"]:
            streak = f"，最长连续 {hit['streak']} 章" if hit["streak"] > 1 else ""
            out.append(f"\n- **{hit['phrase']}**　{hit['count']} 次{streak}。{_locations(hit, True)}")
        if not report["repeats"]:
            out.append("\n选定范围内没有符合条件的片段。")
    out += ["", "## 引文字数复核", ""]
    for r in rows:
        for item in r["counts"]:
            out.append(f"- {_label(r)}第{item['paragraph']}段附近　“{item['quote']}”标为 {item['declared']} 字，"
                       f"按汉字计为 {item['actual']} 字。")
    if not any(r["counts"] for r in rows):
        out.append("未发现紧邻引文的明显字数矛盾。")
    out += ["", "## 逐章定位", "",
            "同段或前后两段内复用至少 6 个汉字的片段列为近处重复，每章最多 5 组。另列出原有 lint 规则命中项。", ""]
    for r in rows:
        out += [f"### {_label(r)}　{r['title']}", "",
                f"{r['words']:,} 字，共 {r['paragraphs']} 段。最长为第 {r['longest_paragraph']} 段"
                f"（{r['longest_words']} 字），至少 100 字的段落有 {r['long_paragraphs']} 段。", ""]
        for hit in r["nearby"]:
            out.append(f"- 近处重复　“{hit['phrase']}”　{_locations(hit, False)}")
        for item in r["lint"]:
            out.append(f"- 第{item['line']}段 · {item['kind']}　{item['excerpt']}")
        if r["nearby"] or r["lint"]:
            out.append("")
    return "\n".join(out).rstrip() + "\n"
