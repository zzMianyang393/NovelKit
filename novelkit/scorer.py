"""章节质量评分与自动重写门禁（番茄签约级 100 分制 + 一票否决红线 + 投稿四大必查戏剧防线）。

两层判定架构：
1. 一票否决红线（Hard Vetoes）：命中任意一条直接判定 FAIL（阻断入库 / 强制打回重写）：
   - 纯汉字字数低于 3000 字（保 100 章 > 30 万字签约底线）或超过 5200 字
   - 与 v1 被拒旧稿五字片段重合度 > 28%（`LAZY_WASH` 防伪洗稿锁）
   - 标题缺失/不合规，或含低俗擦边诱饵词
   - 末段截断（未以完整句末标点 `。！？…”】` 收尾）
   - 机器洗稿畸形标点（`——。`、`——，`、`！？`、`？！`、`！！`、`？？`、`。。`、`，，`）
   - 日式/港台括号引号 `『』`、`「」`、Markdown 残留符 `*`、英文字符 `[A-Za-z]`
   - 第四面墙/大纲泄露词、涉未成年红线词、第一卷提前剧透后期马甲
   - （严格戏剧审计模式 / `apply` 入账时）缺少【番茄投稿四必查】原文逐字证据或伪造引文

2. 六维 100 分制量化审稿评分（默认及格线 88 分，低于 88 分自动打回重写）：
   - 维度 A（20分）：去 AI 腔与标点纯净度（圆点 `·`、破折号 `——`、独立拟声段、AI 高频副词、感叹号、出戏现代网梗）
   - 维度 B（15分）：去“说明书旁白”（心理直译、上帝视角说书腔、廉价震惊套话、五官微表情套话）
   - 维度 C（15分）：叙事节奏、对话占比与段落呼吸感（对话段占比、超长文字墙、段落方差、连段同词起首）
   - 维度 D（15分）：跨章反套路与防同构（与前 5 章开头/结尾相似度、留影石/毒烟等套路 4 章冷却期、章内高频口癖）
   - 维度 E（25分）：番茄投稿前四大必查专项防线
       * E1 防人设崩塌（7分）：核心角色专属 OOC 禁区核查与口头禅复读检查
       * E2 防反派降智（6分）：脸谱化叫嚣拦截 + 反派自爆话多拦截 + 对手筹码/止损算计核查
       * E3 防主角被动（6分）：查找巧合或系统机械救场的措辞，具体选择与后果交由审读
       * E4 防配角工具人（6分）：路人解说席捧哏团拦截 + 无私心应声虫拦截 + 配角独立算盘核查
   - 维度 F（10分）：细纲契合度与章末钩子力度（必出场人物核验、场景推进层次、章末总结腔重扣）
"""
from __future__ import annotations

import json
import re
import statistics
from pathlib import Path
from typing import Any

from .profile import BookProfile, load_profile

DEFAULT_MIN_SCORE = 88

RE_CJK = re.compile(r"[\u4e00-\u9fff]")
RE_TITLE = re.compile(r"^#\s*第(\d+)章\s+(.+)$")
RE_BAD_PUNCT = re.compile(r"——[。，！？；：]|[,，]{2,}|[。]{2,}|[！？!?]{2,}")
RE_JP_QUOTES = re.compile(r"[『』「」]")
RE_ENGLISH = re.compile(r"[A-Za-z]+")
RE_ONOM_LINE = re.compile(r"^[“\"']?[轰嘭砰嗡嗤咔嚓噗嘶啪哗啦叮咚啊哼呃唔嗷]+[！!。…—~～]*[”\"']?$")

AI_ADVERBS = re.compile(r"瞬间|骤然|轰然|缓缓|刹那间|陡然|猛然|霎时间")

SPOONFEED_PATTERNS: list[tuple[str, re.Pattern[str], int]] = [
    ("旁白直译心理", re.compile(r"心中暗道|心里清楚|他很明白|心中冷笑不已|暗自思忖道"), 2),
    ("说书人上帝旁白", re.compile(r"殊不知|要知道|不得不说|毫无疑问|在这一刻|此时此刻"), 2),
    ("廉价震惊套话", re.compile(r"犹如惊雷|如遭雷击|倒吸一口凉气|倒抽一口冷气|眼珠子都快瞪出来|下巴都快掉"), 3),
    ("五官套路微表情", re.compile(r"瞳孔猛地一缩|瞳孔骤缩|瞳孔地震|嘴角勾起一抹弧度|邪魅一笑|三分凉薄"), 2),
]

# ---------------- 番茄四大必查专项正则库 ----------------
# 1) 防人设崩塌：角色专属 OOC 触发器由 设定/<slug>/rules.json 的 persona_ooc_rules 提供
# 2) 防反派降智（低幼叫嚣 + 话多自爆底牌 + 失去理智莽撞）
LOW_IQ_VILLAIN = re.compile(
    r"小畜生找死|不知死活的东西|这怎么可能|不可能，绝对不可能|给我死来|你敢耍我|敬酒不吃吃罚酒|今日便是你的死期"
)
VILLAIN_SELF_SABOTAGE = re.compile(
    r"实话告诉你吧|不妨让你死个明白|反正你今日必死|告诉你也无妨|哈哈哈哈，你以为|气得失去理智|失去理智地冲|脑子一热不管不顾"
)
# 3) 防主角被动（巧合救场 + 系统保姆顶包）
PASSIVE_CRUTCH = re.compile(
    r"无巧不成书|恰巧此时|误打误撞|幸好系统及时|多亏了系统|全靠系统救命|被迫仓促应战|只能被动招架"
)

# 4) 防配角工具人（群体同步反应 + 路人解说捧哏团 + 无私心应声虫）
CROWD_CHORUS = re.compile(
    r"全场死寂|鸦雀无声|众人齐齐|所有人同时|全场一片哗然|四周弟子纷纷|围观众人议论纷纷|一名.{0,4}弟子忍不住惊呼|此子竟恐怖如斯|天呐，那可是"
)
YES_MAN_TOOL = re.compile(r"大人英明神武|主上圣明|属下誓死效忠，绝无二心|全凭大人吩咐，属下万死不辞")

TITLE_BAIT_WORDS = re.compile(r"你也不想|欺师夜|春宵|娇喘|酥胸|玉体|双修夜")

FOURTH_WALL_WORDS = re.compile(
    r"第一卷|第二卷|第三卷|第四卷|上一章|下一章|本章|读者|剧情|男主|女主|天命女主|反派|配角|人设|卡文|水字数|主角光环"
)

MODERN_AI_SLANG = re.compile(
    r"【叮[！!—\-]|卧槽|小萌新|萌新|大佬|电子烟花|手搓|简直离谱|软萌|小白兔|白切黑|名场面|贴脸开大|撒花|吃瓜群众|芭比Q|泰裤辣|绝绝子|奥斯卡|小金人|血条|经验值|氪金|外挂|剧本|爽文"
)

COMPLIANCE_REDLINES = re.compile(r"萝莉|幼女|童颜巨乳|稚嫩娇躯|未发育")

ENDING_SUMMARY_SLOP = re.compile(
    r"一切才刚刚开始|未来的路还很长|新的风暴即将|暴风雨前的宁静|命运的齿轮|注定是一个不眠之夜|好戏才刚刚开场|新篇章"
)


FOUR_CHECKS_SPEC: list[tuple[str, str]] = [
    ("persona_anchor", "防人设崩塌（核心角色贴合底色的具体动作/抉择原句）"),
    ("antagonist_iq", "防反派降智（对手/阻力方基于利益、底牌或止损逻辑出招的原句）"),
    ("protagonist_agency", "防主角被动（主角主动设局、试探、藏招或反客为主的原句）"),
    ("supporting_agenda", "防配角工具人（配角出于自身私心、避祸或牟利打小算盘的原句）"),
]


def _load_persona_bible(slug: str = "") -> dict[str, Any]:
    p = Path("设定") / slug / "05_人物言行圣经.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _cn_count(text: str) -> int:
    return len(RE_CJK.findall(text))


def _cjk_only(text: str) -> str:
    return "".join(RE_CJK.findall(text or ""))


def _bigrams(text: str) -> set[str]:
    chars = _cjk_only(text)
    if len(chars) < 2:
        return set()
    return {chars[i : i + 2] for i in range(len(chars) - 1)}


def _jaccard(a: str, b: str) -> float:
    sa, sb = _bigrams(a), _bigrams(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / max(1, len(sa | sb))


def _ngram_overlap(cur_text: str, old_text: str, n: int = 5) -> float:
    c_new = _cjk_only(cur_text)
    c_old = _cjk_only(old_text)
    if len(c_new) < n or len(c_old) < n:
        return 0.0
    s_new = {c_new[i : i + n] for i in range(len(c_new) - n + 1)}
    s_old = {c_old[i : i + n] for i in range(len(c_old) - n + 1)}
    if not s_new:
        return 0.0
    return len(s_new & s_old) / len(s_new)


def _line_of_pos(raw: str, pos: int) -> int:
    return raw.count("\n", 0, pos) + 1


def _find_evidence(raw: str, pattern: re.Pattern[str], limit: int = 3) -> list[str]:
    out: list[str] = []
    for m in pattern.finditer(raw):
        ln = _line_of_pos(raw, m.start())
        start = max(0, m.start() - 10)
        end = min(len(raw), m.end() + 10)
        snippet = raw[start:end].replace("\n", " ").strip()
        out.append(f"L{ln}「{snippet}」")
        if len(out) >= limit:
            break
    return out


def _line_numbers_of_phrase(raw: str, phrase: str, limit: int = 4) -> list[int]:
    if not phrase:
        return []
    out: list[int] = []
    for idx, line in enumerate(raw.split("\n"), 1):
        if phrase in line:
            out.append(idx)
            if len(out) >= limit:
                break
    return out


def _body_paragraph_line_numbers(raw: str, has_header: bool) -> list[int]:
    """返回 body_lines 中每一段对应的原始文本 1-based 行号。"""
    non_empty = [idx for idx, line in enumerate(raw.split("\n"), 1) if line.strip()]
    if has_header and non_empty:
        first_line = raw.split("\n")[non_empty[0] - 1].strip()
        if RE_TITLE.match(first_line):
            return non_empty[1:]
    return non_empty


def _enrich_deductions(deductions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """为每条扣分补齐结构化的触发行号（lines）与对比章节（compare_chapters）。"""
    out: list[dict[str, Any]] = []
    for d in deductions:
        item = dict(d)
        reason = str(item.get("reason") or "")
        if "lines" not in item:
            found_lines = sorted({int(x) for x in re.findall(r"L(\d+)", reason)})
            item["lines"] = found_lines
        if "compare_chapters" not in item:
            found_chs: set[int] = set()
            for m in re.finditer(r"第([\d、]+)章", reason):
                for part in m.group(1).split("、"):
                    if part.isdigit():
                        found_chs.add(int(part))
            item["compare_chapters"] = sorted(found_chs)
        out.append(item)
    return out


def verify_four_checks(body: str, extract_data: dict[str, Any] | None) -> list[dict[str, str]]:
    """校验 chXXXX_extract.json 中的 fanqie_four_checks 四大必查逐字原文证据。"""
    issues: list[dict[str, str]] = []
    if not isinstance(extract_data, dict):
        issues.append({
            "code": "MISSING_4CHECKS",
            "message": "缺少抽取账本 JSON，无法核验【番茄四大必查】原文证据",
            "fix": "在 chXXXX_extract.json 中补齐 fanqie_four_checks 四项结论与正文逐字引文（>=12个汉字）",
        })
        return issues

    fc = extract_data.get("fanqie_four_checks")
    if not isinstance(fc, dict):
        issues.append({
            "code": "MISSING_4CHECKS",
            "message": "extract.json 中未填写 `fanqie_four_checks`（人设/反派智商/主角主动权/配角私心四项证据）",
            "fix": "在 extract.json 顶层加入 `fanqie_four_checks`，为四项分别提供 `logic` 说明与正文逐字 `quote`（>=12汉字）",
        })
        return issues

    body_cjk = _cjk_only(body)
    seen_quotes: set[str] = set()
    for key, desc in FOUR_CHECKS_SPEC:
        item = fc.get(key)
        if not isinstance(item, dict):
            issues.append({
                "code": f"4CHECK_{key.upper()}",
                "message": f"缺少【{desc}】核验项 `{key}`",
                "fix": f"补充 `{key}: {{\"logic\": \"...\", \"quote\": \"正文至少12字原句\"}}`",
            })
            continue
        logic = str(item.get("logic") or "").strip()
        quote = str(item.get("quote") or "").strip()
        q_cjk = _cjk_only(quote)
        if len(logic) < 8:
            issues.append({
                "code": f"4CHECK_{key.upper()}_LOGIC",
                "message": f"`{key}` 的戏剧逻辑说明过短或为空",
                "fix": f"具体说明本章如何落实【{desc}】（不少于8字）",
            })
        if len(q_cjk) < 12:
            issues.append({
                "code": f"4CHECK_{key.upper()}_SHORT",
                "message": f"`{key}` 引用的正文证据不足 12 个纯汉字：「{quote}」",
                "fix": "从本章正文中直接复制一段 >=12 个汉字的完整动作/台词原句作为铁证",
            })
        elif q_cjk not in body_cjk:
            issues.append({
                "code": f"4CHECK_{key.upper()}_FAKE",
                "message": f"`{key}` 的引文在正文中不存在（疑似概括伪造）：「{quote[:28]}」",
                "fix": "严禁编造或改写引文！必须逐字精确截取本章正文真实存在的句子",
            })
        elif q_cjk in seen_quotes:
            issues.append({
                "code": f"4CHECK_{key.upper()}_DUP",
                "message": f"`{key}` 与其他核验项复用了同一句引文，敷衍凑数",
                "fix": "四项必查必须分别引用正文中不同段落的独立证据",
            })
        else:
            seen_quotes.add(q_cjk)
    return issues


def score_chapter(
    raw_text: str,
    chapter_no: int = 0,
    outline: dict[str, Any] | None = None,
    prev_texts: list[tuple[int, str]] | None = None,
    min_score: int = DEFAULT_MIN_SCORE,
    has_header: bool = True,
    v1_reference_text: str = "",
    extract_data: dict[str, Any] | None = None,
    require_four_checks: bool = False,
    dead_characters: list[str] | None = None,
    slug: str = "",
    profile: BookProfile | None = None,
    prev_sources: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行本地规则门禁。分数表示已知问题的扣分情况。"""
    from .detect import _quote_counts, _repeats
    prof = profile or load_profile(slug)
    raw = (raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    vetoes: list[dict[str, str]] = []
    deductions: list[dict[str, Any]] = []

    if not lines:
        return {
            "chapter_no": chapter_no,
            "score": 0,
            "min_score": min_score,
            "passed": False,
            "cn_chars": 0,
            "vetoes": [{"code": "EMPTY", "message": "章节内容为空", "fix": "重新撰写完整章节正文"}],
            "dimensions": {},
            "deductions": [],
        }

    title_line = lines[0] if has_header else ""
    title_text = ""
    body_lines = lines
    if has_header:
        m_title = RE_TITLE.match(title_line)
        if not m_title:
            vetoes.append({
                "code": "BAD_HEADER",
                "message": f"首行标题格式不合规：{title_line[:40]}",
                "fix": f"首行必须严格为 `# 第{chapter_no or 'x'}章 章节标题`（仅限阿拉伯数字）",
            })
        else:
            no_in_title = int(m_title.group(1))
            title_text = m_title.group(2).strip()
            if chapter_no and no_in_title != chapter_no:
                vetoes.append({
                    "code": "WRONG_CHAPTER_NO",
                    "message": f"标题章号（第{no_in_title}章）与目标章号（第{chapter_no}章）不一致",
                    "fix": f"修正首行标题为 `# 第{chapter_no}章 {title_text}`",
                })
            if len(title_text) < 4 or len(title_text) > 20:
                vetoes.append({
                    "code": "TITLE_LEN",
                    "message": f"章节标题长度异常（{len(title_text)}字）：{title_text}",
                    "fix": "将章节标题控制在 5–16 字之间，凝练有力",
                })
            if TITLE_BAIT_WORDS.search(title_text):
                vetoes.append({
                    "code": "TITLE_BAIT",
                    "message": f"标题含网文低质擦边诱饵词：{title_text}",
                    "fix": "改用古典叙事或博弈冲突型标题，去除低俗擦边暗示",
                })
            body_lines = lines[1:]

    body = "\n\n".join(body_lines)
    cn_chars = _cn_count(body)

    # ---------------- Tier 0: 一票否决红线 ----------------
    if prof.min_cn_chars and cn_chars < prof.min_cn_chars:
        vetoes.append({
            "code": "TOO_SHORT",
            "message": f"正文纯汉字仅 {cn_chars} 字，低于本书下限 {prof.min_cn_chars} 字",
            "fix": f"通过增加实质交锋回合、环境动作细节或余波消化拍扩充至少 {prof.min_cn_chars - cn_chars + 150} 纯汉字，严禁靠心理旁白注水",
        })
    elif prof.max_cn_chars and cn_chars > prof.max_cn_chars:
        vetoes.append({
            "code": "TOO_LONG",
            "message": f"正文纯汉字达 {cn_chars} 字，超过单章上限 {prof.max_cn_chars} 字",
            "fix": "删减冗余铺垫或按自然事件收束精简" + (f"至 {prof.length_hint} 纯汉字区间" if prof.length_hint else f"至 {prof.max_cn_chars} 字以内"),
        })

    last_line = body_lines[-1] if body_lines else ""
    if last_line and last_line[-1] not in "。！？…”】》":
        vetoes.append({
            "code": "TRUNCATED_END",
            "message": f"末段疑似截断，未以完整标点收尾：「{last_line[-25:]}」",
            "fix": "补全末段最后一句并以规范句末标点收束",
        })

    bad_punct_ev = _find_evidence(raw, RE_BAD_PUNCT)
    if bad_punct_ev:
        vetoes.append({
            "code": "MALFORMED_PUNCT",
            "message": f"存在机器洗稿畸形标点：{', '.join(bad_punct_ev)}",
            "fix": "彻底清除 `——。`、`？！`、`！！`、`。。` 等畸形组合标点",
        })

    jp_ev = _find_evidence(raw, RE_JP_QUOTES)
    if jp_ev:
        vetoes.append({
            "code": "JP_QUOTES",
            "message": f"存在禁用括号引号 `『』/「」`：{', '.join(jp_ev)}",
            "fix": "大陆网文规范一律改用中文弯引号 `“”` 与 `‘’` 或《》",
        })

    if "*" in raw or "```" in raw or re.search(r"(?m)^#{2,}\s", raw):
        vetoes.append({
            "code": "MARKDOWN_LEAK",
            "message": "正文残留 Markdown 星号 `*`、子标题 `##` 或代码块围栏",
            "fix": "清除正文内一切 Markdown 格式标记，只保留首行 `# 第x章 标题`",
        })

    eng_ev = _find_evidence(raw, RE_ENGLISH)
    if eng_ev:
        vetoes.append({
            "code": "ENGLISH_LEAK",
            "message": f"正文出现英文字母：{', '.join(eng_ev)}",
            "fix": "将一切英文缩写或字母替换为纯正中文表达",
        })

    fw_ev = _find_evidence(raw, FOURTH_WALL_WORDS)
    if fw_ev:
        vetoes.append({
            "code": "FOURTH_WALL",
            "message": f"出现第四面墙/大纲泄露词：{', '.join(fw_ev)}",
            "fix": "删除打破第四面墙的元叙事词汇，改为世界内视角表述",
        })

    comp_ev = _find_evidence(raw, COMPLIANCE_REDLINES)
    if comp_ev:
        vetoes.append({
            "code": "COMPLIANCE_RISK",
            "message": f"触碰平台未成年/低俗审核红线词：{', '.join(comp_ev)}",
            "fix": prof.compliance_hint or "立即删除涉未成年/低俗特征描写，相关角色须设定为成年人",
        })
    if prof.banned_words:
        hit_banned = [w for w in prof.banned_words if w in raw]
        if hit_banned:
            vetoes.append({
                "code": "BANNED_WORD",
                "message": f"命中本书禁写/合规词表：{', '.join(hit_banned[:6])}",
                "fix": "删除或改写上述禁写词（词表配置在 设定/<slug>/rules.json 的 banned_words）",
            })
    if prof.name_typos:
        hit_typos = [f"{bad}→{good}" for bad, good in prof.name_typos.items() if bad in raw]
        if hit_typos:
            deductions.append({
                "dim": "A.去AI腔与标点",
                "points": -3,
                "reason": f"命中专名误写：{', '.join(hit_typos[:5])}",
                "fix": "按标准专名统一替换（配置在 rules.json 的 name_typos）",
            })

    if prof.spoiler_pattern and (chapter_no == 0 or chapter_no <= prof.spoiler_until):
        sp_ev = _find_evidence(raw, prof.spoiler_pattern)
        if sp_ev:
            vetoes.append({
                "code": "SPOILER_LOCK",
                "message": f"提前泄露后期设定（第 {prof.spoiler_until} 章前不得出现）：{', '.join(sp_ev)}",
                "fix": "严格遵守 secret_from 剧透锁，在解锁章节前不得提及这些后期设定",
            })

    if v1_reference_text:
        overlap_5 = _ngram_overlap(body, v1_reference_text, n=5)
        if overlap_5 > 0.28:
            vetoes.append({
                "code": "LAZY_WASH",
                "message": f"与 v1 被拒旧稿五字片段重合度高达 {overlap_5:.1%}（上限 28%），属浅层改字/换标点伪洗稿",
                "fix": "严禁在旧稿上只做标点或近义词替换！必须按场景重新组织镜头、动作细节与对峙台词",
            })

    if require_four_checks or (isinstance(extract_data, dict) and "fanqie_four_checks" in extract_data):
        fc_issues = verify_four_checks(body, extract_data)
        if require_four_checks:
            vetoes.extend(fc_issues)

    # 防已死角色诈尸开口说话（允许回忆/抄家/提及尸首旧事，但严禁写活开口对话）
    if dead_characters:
        for dc in dead_characters:
            if not dc or dc not in body:
                continue
            live_talk_pat = re.compile(
                rf"{re.escape(dc)}(?:冷笑|怒喝|尖叫|开口|拱手|跪倒|厉声|沉声|笑道|喝道|忙道).{{0,12}}[：“\"]"
            )
            res_ev = _find_evidence(raw, live_talk_pat, 1)
            if res_ev:
                vetoes.append({
                    "code": "DEAD_RESURRECT",
                    "message": f"前文已死亡/退场角色【{dc}】在本章疑似诈尸开口行动：{', '.join(res_ev)}",
                    "fix": f"核对人物生死台账，【{dc}】此前已死，仅可作为旧事/遗物被提及，严禁写活出场",
                })

    # ---------------- Tier 1: 六维 100 分制评分 ----------------
    # 维度 A：去 AI 腔与标点纯净度（20 分）
    dim_a = 20
    dots_ev = _find_evidence(raw, re.compile(r"·"))
    dots_cnt = raw.count("·")
    if dots_cnt > 0:
        pen = min(8, dots_cnt * 3)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"出现 {dots_cnt} 处页游式圆点 `·`（{', '.join(dots_ev)}）",
            "fix": "去掉 `三阶上品·太阴玄幡` 这类中间点，改为自然汉语偏正短语",
        })

    em_cnt = body.count("——")
    if em_cnt > 2:
        pen = min(8, (em_cnt - 2) * 2)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"破折号 `——` 使用过多（共 {em_cnt} 处，上限 2 处）",
            "fix": "将解释性破折号拆为短句、逗号或句号，消除 AI 翻译腔",
        })

    onom_lines = [ln for ln in body_lines if RE_ONOM_LINE.match(ln)]
    if onom_lines:
        pen = min(8, len(onom_lines) * 3)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"存在 {len(onom_lines)} 处独立成段拟声词（如「{onom_lines[0]}」）",
            "fix": "严禁拟声词单独成段，改为器物受力、砖石崩裂或气机震荡的具体动作描写",
        })

    adv_cnt = len(AI_ADVERBS.findall(body))
    adv_limit = max(3, int(cn_chars / 1000 * 1.2))
    if adv_cnt > adv_limit:
        pen = min(6, (adv_cnt - adv_limit) * 2)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"AI 高频套路副词（瞬间/骤然/轰然/缓缓/陡然等）达 {adv_cnt} 次（上限 {adv_limit} 次）",
            "fix": "删去空洞的速度副词，直接用动作先后与物理结果体现快慢",
        })

    excl_cnt = body.count("！") + body.count("!")
    if excl_cnt > 15:
        pen = min(6, excl_cnt - 15)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"感叹号达 {excl_cnt} 个（上限 15 个），情绪廉价透支",
            "fix": "把普通叙述和冷硬对话句尾的 `！` 改为 `。`，只留真正生死爆发点",
        })

    sys_bracket_lines = [ln for ln in body_lines if ln.startswith("【") and ln.endswith("】")]
    sys_cliche_ev = _find_evidence(body, prof.sys_cliche) if prof.sys_cliche else []
    if len(sys_bracket_lines) > 5:
        pen = min(6, (len(sys_bracket_lines) - 5) * 2)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"系统面板行多达 {len(sys_bracket_lines)} 行，呈页游属性表刷屏感",
            "fix": "精简系统提示至 1–4 行关键信息，严禁铺排冗长属性面板",
        })
    if sys_cliche_ev:
        pen = min(6, len(sys_cliche_ev) * 3)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"命中套路化系统弹窗老梗：{', '.join(sys_cliche_ev)}",
            "fix": "删除固定打卡式『乐子统在识海里嗑瓜子/选项一选项二』模板，按当场局势自然触发或整章不弹",
        })
    slang_ev = _find_evidence(raw, MODERN_AI_SLANG)
    if slang_ev:
        pen = min(8, len(MODERN_AI_SLANG.findall(raw)) * 4)
        dim_a -= pen
        deductions.append({
            "dim": "A.去AI腔与标点",
            "points": -pen,
            "reason": f"出现出戏现代网梗/低质系统腔：{', '.join(slang_ev)}",
            "fix": "删除『叮！/卧槽/小萌新/电子烟花/奥斯卡/手搓/白切黑』等廉价网梗，系统吐槽保持古风冷幽默",
        })
    dim_a = max(0, dim_a)

    # 维度 B：去“说明书旁白”（15 分）
    dim_b = 15
    for label, pat, unit_pen in SPOONFEED_PATTERNS:
        hits = list(pat.finditer(body))
        if hits:
            ev = _find_evidence(raw, pat, 2)
            pen = min(6, len(hits) * unit_pen)
            dim_b -= pen
            deductions.append({
                "dim": "B.去说明书旁白",
                "points": -pen,
                "reason": f"{label} {len(hits)} 处（{', '.join(ev)}）",
                "fix": "应用 InkOS 语义去水原则：动作已演出的情绪禁止旁白再翻译一遍",
            })
    dim_b = max(0, dim_b)

    # 维度 C：叙事节奏、对话张力与段落呼吸感（15 分）
    dim_c = 15
    para_lengths = [_cn_count(p) for p in body_lines if _cn_count(p) > 0]
    n_paras = max(1, len(body_lines))
    dlg_paras = sum(1 for p in body_lines if "“" in p or '"' in p)
    dlg_ratio = dlg_paras / n_paras

    if dlg_ratio < 0.16:
        dim_c -= 6
        deductions.append({
            "dim": "C.节奏与段落呼吸",
            "points": -6,
            "reason": f"对话段落占比过低（仅 {dlg_ratio:.0%}），读感偏梗概说明书",
            "fix": "将总结性叙述拆解为人物当面交锋、试探与动作博弈（目标对话段占比 22%–58%）",
        })
    elif dlg_ratio > 0.68:
        dim_c -= 5
        deductions.append({
            "dim": "C.节奏与段落呼吸",
            "points": -5,
            "reason": f"对话段落占比过高（达 {dlg_ratio:.0%}），缺乏环境、器物与动作支点",
            "fix": "在交锋台词之间补入人物站位、器物细节与气机压迫描写",
        })

    long_walls = [ln_len for ln_len in para_lengths if ln_len > 220]
    if long_walls:
        pen = min(6, len(long_walls) * 2)
        dim_c -= pen
        deductions.append({
            "dim": "C.节奏与段落呼吸",
            "points": -pen,
            "reason": f"存在 {len(long_walls)} 个超 220 字大段文字墙（最长 {max(long_walls)} 字）",
            "fix": "按动作转折与视线切换拆分大段，保持长短段错落呼吸感",
        })

    if len(para_lengths) >= 8:
        stdev = statistics.pstdev(para_lengths)
        if stdev < 20:
            dim_c -= 4
            deductions.append({
                "dim": "C.节奏与段落呼吸",
                "points": -4,
                "reason": f"段落长度过于均质机械（标准差仅 {stdev:.1f}）",
                "fix": "交锋紧迫处用 10–30 字短促单句提速，铺陈与余波处用 70–140 字中段压稳节奏",
            })

    same_start_clusters = 0
    run_len = 1
    prev_head = ""
    for p in body_lines:
        cjk = _cjk_only(p)
        head = cjk[:2] if len(cjk) >= 2 else ""
        if head and head == prev_head:
            run_len += 1
            if run_len == 3:
                same_start_clusters += 1
        else:
            run_len = 1
            prev_head = head
    if same_start_clusters > 0:
        pen = min(5, same_start_clusters * 2)
        dim_c -= pen
        deductions.append({
            "dim": "C.节奏与段落呼吸",
            "points": -pen,
            "reason": f"出现 {same_start_clusters} 组连续三段以上相同二字起首",
            "fix": "变换主语切入角度（从环境、对手动作、器物声响切入）",
        })
    dim_c = max(0, dim_c)

    # 维度 D：跨章反套路与防同构（15 分）
    dim_d = 15
    if prev_texts:
        cur_open = "".join(body_lines[:2])
        cur_close = "".join(body_lines[-2:])
        max_open_sim, max_close_sim = 0.0, 0.0
        sim_open_ch, sim_close_ch = 0, 0
        for p_no, p_raw in prev_texts[-5:]:
            p_lines = [ln.strip() for ln in p_raw.splitlines() if ln.strip()]
            if p_lines and p_lines[0].startswith("#"):
                p_lines = p_lines[1:]
            if len(p_lines) >= 2:
                osim = _jaccard(cur_open, "".join(p_lines[:2]))
                csim = _jaccard(cur_close, "".join(p_lines[-2:]))
                if osim > max_open_sim:
                    max_open_sim, sim_open_ch = osim, p_no
                if csim > max_close_sim:
                    max_close_sim, sim_close_ch = csim, p_no

        if max_open_sim > 0.30:
            dim_d -= 5
            deductions.append({
                "dim": "D.跨章反套路",
                "points": -5,
                "reason": f"开篇两段与第{sim_open_ch}章开头用词高度同构（相似度 {max_open_sim:.0%}）",
                "fix": "改换本章切入镜头（直接从对话冲突、器物异变或对手视角切入）",
            })
        if max_close_sim > 0.30:
            dim_d -= 5
            deductions.append({
                "dim": "D.跨章反套路",
                "points": -5,
                "reason": f"结尾两段与第{sim_close_ch}章收尾高度同构（相似度 {max_close_sim:.0%}）",
                "fix": "重写章末收束拍，换用不同形态的悬念或余波落点",
            })

        # 目录标题句式防同构：严禁满目录全是『前半句，后半句』AI 对仗双句标题
        if "，" in title_text or " " in title_text:
            prev_comma_titles = 0
            for _, p_raw in prev_texts[-4:]:
                first_ln = (p_raw.lstrip().splitlines() or [""])[0]
                pm = RE_TITLE.match(first_ln.strip())
                ptitle = pm.group(2).strip() if pm else ""
                if "，" in ptitle or " " in ptitle:
                    prev_comma_titles += 1
            if prev_comma_titles >= 2:
                dim_d -= 5
                deductions.append({
                    "dim": "D.跨章反套路",
                    "points": -5,
                    "reason": f"目录标题同构：近5章已有 {prev_comma_titles + 1} 章采用『前半句，后半句』双句标题（{title_text}），极易在目录页暴露AI感",
                    "fix": "改用 4–10 字无逗号利落单句标题（如器物、冷台词或动作特写），确保全书单句标题占比过半",
                })

        outline_str = str(outline or "")
        for tac_name, tac_pat in prof.tactic_groups.items():
            cur_hits = len(tac_pat.findall(body))
            if cur_hits and not tac_pat.search(outline_str):
                prior = [n for n, p_raw in prev_texts[-4:] if tac_pat.search(p_raw)]
                if len(prior) >= 2:
                    m_tac = tac_pat.search(body)
                    snippet = m_tac.group(0)[:55] if m_tac else ""
                    hit_lines = _line_numbers_of_phrase(raw, snippet)
                    ln_tag = ("（" + ",".join(f"L{n}" for n in hit_lines) + "）") if hit_lines else ""
                    dim_d -= 5
                    deductions.append({
                        "rule": "TACTIC_COOLDOWN",
                        "dim": "D.跨章反套路",
                        "points": -5,
                        "lines": hit_lines,
                        "compare_chapters": sorted(prior),
                        "evidence": [f"L{n}「{snippet}」" for n in hit_lines[:2]] or [f"「{snippet}」"],
                        "reason": f"【{tac_name}】本章命中「{snippet}」{ln_tag}，近章也命中（第{'、'.join(map(str, prior))}章）",
                        "fix": "核对是否在重复同一反应或破局办法。保留有情节作用的呼应，删多余的动作或改变局面的成因。",
                    })

        # 跨章重复动作/措辞检查（如连续多章重复“往空空如也的腰间一摸”）
        cur_tag = chapter_no or 999999
        cross_paras: list[tuple[int, int, str]] = []
        for p_no, p_raw in prev_texts[-5:]:
            p_lines = [ln.strip() for ln in p_raw.splitlines() if ln.strip()]
            if p_lines and p_lines[0].startswith("#"):
                p_lines = p_lines[1:]
            for idx_p, pln in enumerate(p_lines, 1):
                cross_paras.append((int(p_no), idx_p, pln))
        for idx_p, bln in enumerate(body_lines, 1):
            cross_paras.append((cur_tag, idx_p, bln))
        cross_hits = [
            h for h in _repeats(cross_paras, 8, limit=6)
            if any(loc["chapter"] == cur_tag for loc in h["locations"])
            and any(loc["chapter"] != cur_tag for loc in h["locations"])
        ]
        if cross_hits:
            top_hits = cross_hits[:3]
            all_lines: list[int] = []
            all_prior: set[int] = set()
            ev_parts: list[str] = []
            for h in top_hits:
                phrase = h["phrase"]
                h_lines = _line_numbers_of_phrase(raw, phrase, limit=2)
                h_prior = sorted({int(loc["chapter"]) for loc in h["locations"] if loc["chapter"] != cur_tag})
                all_lines.extend(h_lines)
                all_prior.update(h_prior)
                ln_str = ",".join(f"L{n}" for n in h_lines) if h_lines else "正文"
                ev_parts.append(f"{ln_str}「{phrase}」(见第{'、'.join(map(str, h_prior))}章)")
            pen = min(5, len(top_hits) * 2)
            dim_d -= pen
            deductions.append({
                "rule": "CROSS_CHAPTER_REPEAT",
                "dim": "D.跨章反套路",
                "points": -pen,
                "lines": sorted(set(all_lines)),
                "compare_chapters": sorted(all_prior),
                "evidence": ev_parts,
                "reason": f"跨章重复动作/措辞：{'；'.join(ev_parts)}",
                "fix": "删去机械复用的习惯动作或套句，换用贴合当下场景的新反应与肢体细节",
            })

    phrase_counts: dict[str, int] = {}
    stop_4 = {"太虚剑宗", "大罗魔宗", "混沌鸿蒙", "太阴魔煞", "太初道源", "中品灵石", "下品灵石", "上品灵石", "外务管事", "执法堂的"}
    for seg in re.split(r"[，。！？；：“”‘’（）\s]+", body):
        cjk = _cjk_only(seg)
        for i in range(len(cjk) - 3):
            g4 = cjk[i : i + 4]
            if g4 not in stop_4:
                phrase_counts[g4] = phrase_counts.get(g4, 0) + 1
    over_phrases = sorted([(k, v) for k, v in phrase_counts.items() if v >= 8], key=lambda x: -x[1])
    if len(over_phrases) >= 4:
        sample = ", ".join(f"「{k}」×{v}" for k, v in over_phrases[:3])
        dim_d -= 4
        deductions.append({
            "dim": "D.跨章反套路",
            "points": -4,
            "reason": f"章内固定四字短语高频复读：{sample}",
            "fix": "替换同义指代与动作描写，消除同一章内的词汇复读感",
        })
    dim_d = max(0, dim_d)

    # ---------------- 维度 E：番茄投稿四大必查专项防线（25 分） ----------------
    # E1: 防人设崩塌与言行失真（7 分：OOC禁区 + 思考/做事/语言辨识度锚点 + 口头禅防刷屏）
    e1 = 7
    pb = _load_persona_bible(slug)
    pb_chars = pb.get("characters") if isinstance(pb, dict) else {}
    max_cp_rep = int((pb.get("meta") or {}).get("max_catchphrase_repeats_per_chapter", 2)) if isinstance(pb, dict) else 2

    for cname, rule_desc, ooc_pat in prof.persona_ooc_rules:
        if cname in body:
            ooc_ev = _find_evidence(raw, ooc_pat, 2)
            if ooc_ev:
                e1 -= 5
                deductions.append({
                    "dim": "E1.防人设崩塌",
                    "points": -5,
                    "reason": f"{cname}疑似人设崩塌（{', '.join(ooc_ev)}）",
                    "fix": rule_desc,
                })

    if isinstance(pb_chars, dict):
        PRONOUN_SKIP = {"本座", "朕", "老夫", "清霜", "本使", "师兄", "陆师兄"}
        for cname, cspec in pb_chars.items():
            if not isinstance(cspec, dict):
                continue
            mentions = body.count(cname)
            if mentions == 0:
                continue
            # 1) 圣经自定义 OOC 禁区核查
            fooc = cspec.get("forbidden_ooc_regex")
            if fooc:
                fooc_ev = _find_evidence(raw, re.compile(fooc), 2)
                if fooc_ev and not any(cname in d["reason"] and d["dim"] == "E1.防人设崩塌" for d in deductions):
                    e1 -= 5
                    deductions.append({
                        "dim": "E1.防人设崩塌",
                        "points": -5,
                        "reason": f"{cname}言行触碰人设禁区（{', '.join(fooc_ev)}）",
                        "fix": f"严格贴合{cname}固定底色：{cspec.get('core_temperament', '')[:60]}",
                    })
            # 3) 口头禅防复读上限（>=4 字标志性口头禅单章超过 max_cp_rep 次视为机械刷屏）
            for cp in cspec.get("catchphrases") or []:
                if not cp or cp in PRONOUN_SKIP or len(cp) < 3:
                    continue
                cp_cnt = body.count(cp)
                if cp_cnt > max_cp_rep:
                    e1 -= 3
                    deductions.append({
                        "dim": "E1.防人设崩塌",
                        "points": -3,
                        "reason": f"{cname}的标志口头禅「{cp}」单章重复达 {cp_cnt} 次（上限 {max_cp_rep} 次），呈机械贴标签感",
                        "fix": f"保留最关键的 1 处「{cp}」，其余改用{cname}的肢体微动作与做事逻辑体现性格",
                    })
    e1 = max(0, e1)

    # E2: 防反派降智（6 分）
    e2 = 6
    v_roar_ev = _find_evidence(raw, LOW_IQ_VILLAIN, 3)
    v_roar_cnt = len(LOW_IQ_VILLAIN.findall(body))
    if v_roar_cnt > 0:
        pen = min(6, v_roar_cnt * 3)
        e2 -= pen
        deductions.append({
            "dim": "E2.防反派降智",
            "points": -pen,
            "reason": f"出现 {v_roar_cnt} 处脸谱化反派降智叫嚣（{', '.join(v_roar_ev)}）",
            "fix": "反派施压必须拿宗规、账册、阵法或利害底牌说话，禁止喊『小畜生找死/这怎么可能』",
        })
    v_sab_ev = _find_evidence(raw, VILLAIN_SELF_SABOTAGE, 2)
    if v_sab_ev:
        pen = min(6, len(v_sab_ev) * 4)
        e2 -= pen
        deductions.append({
            "dim": "E2.防反派降智",
            "points": -pen,
            "reason": f"反派出现『话多自爆底牌/失去理智硬冲』降智桥段（{', '.join(v_sab_ev)}）",
            "fix": "对手在劣势下应懂得试探、封口、丢车保帅或及时止损，严禁为了送人头强行自爆机密",
        })
    e2 = max(0, e2)

    # E3: 防主角被动（6 分）
    e3 = 6
    crutch_ev = _find_evidence(raw, PASSIVE_CRUTCH, 2)
    if crutch_ev:
        pen = min(6, len(crutch_ev) * 3)
        e3 -= pen
        deductions.append({
            "dim": "E3.防主角被动",
            "points": -pen,
            "reason": f"主角破局依赖巧合或系统机械救场（{', '.join(crutch_ev)}）",
            "fix": "遵守因果归属铁律：破局筹码须由主角自己提前埋设或当场设套撬动，严禁靠巧合/系统白送",
        })
    e3 = max(0, e3)

    # E4: 防配角工具人（6 分）
    e4 = 6
    chorus_ev = _find_evidence(raw, CROWD_CHORUS, 2)
    if chorus_ev:
        pen = min(6, len(CROWD_CHORUS.findall(body)) * 3)
        e4 -= pen
        deductions.append({
            "dim": "E4.防配角工具人",
            "points": -pen,
            "reason": f"配角沦为路人解说席/群体同步震惊捧哏团（{', '.join(chorus_ev)}）",
            "fix": "删掉围观群演同步惊呼解说，改为在场具名配角基于自身立场（怕受牵连、想分一杯羹、观望风向）的具体反应",
        })
    yesman_ev = _find_evidence(raw, YES_MAN_TOOL, 2)
    if yesman_ev:
        e4 -= 4
        deductions.append({
            "dim": "E4.防配角工具人",
            "points": -4,
            "reason": f"下属/配角台词呈无私心口号式应声虫（{', '.join(yesman_ev)}）",
            "fix": "给每个配角保留趋利避害的小算盘（如讨好中带试探、办差时留退路），拒绝纸片传声筒",
        })
    e4 = max(0, e4)

    dim_e = e1 + e2 + e3 + e4

    # ---------------- 维度 F：细纲契合度与钩子完成度（10 分） ----------------
    dim_f = 10
    para_line_map = _body_paragraph_line_numbers(raw, has_header)
    for finding in _quote_counts(body_lines)[:2]:
        dim_f -= 3
        p_idx = int(finding["paragraph"]) - 1
        line_no = para_line_map[p_idx] if 0 <= p_idx < len(para_line_map) else int(finding["paragraph"])
        deductions.append({
            "rule": "QUOTE_COUNT",
            "dim": "F.引文一致性",
            "points": -3,
            "lines": [line_no],
            "compare_chapters": [],
            "evidence": [f"L{line_no}「{finding['quote']}」"],
            "reason": f"L{line_no}「{finding['quote']}」标为{finding['declared']}字，实际为{finding['actual']}个汉字",
            "fix": "修正字数或省略字数说明。",
        })
    if outline and isinstance(outline, dict):
        req_chars = outline.get("characters") or []
        missing_chars: list[str] = []
        for ch_name in req_chars:
            base_name = str(ch_name).split("（")[0].split("(")[0].strip()
            if not base_name or len(base_name) < 2:
                continue
            if base_name not in body and base_name[-2:] not in body:
                missing_chars.append(base_name)
        if missing_chars:
            pen = min(6, len(missing_chars) * 3)
            dim_f -= pen
            deductions.append({
                "dim": "F.细纲契合与钩子",
                "points": -pen,
                "reason": f"细纲要求出场的核心人物未在正文体现：{', '.join(missing_chars)}",
                "fix": f"核对本章细纲，确保 {', '.join(missing_chars)} 的戏份或关键线索准确落地",
            })

    tail_text = "".join(body_lines[-3:])
    slop_end = _find_evidence(tail_text, ENDING_SUMMARY_SLOP)
    if slop_end:
        dim_f -= 5
        deductions.append({
            "dim": "F.细纲契合与钩子",
            "points": -5,
            "reason": f"章末收尾落入 AI 总结预告套话（{', '.join(slop_end)}）",
            "fix": "删去空洞预告感叹，停在具体动作、新筹码亮出或突发异变的那一秒",
        })

    if len(body_lines) < 18:
        dim_f -= 4
        deductions.append({
            "dim": "F.细纲契合与钩子",
            "points": -4,
            "reason": f"全章仅 {len(body_lines)} 个自然段，场景展开度不足",
            "fix": "将本章细纲拆足 2–4 个递进场景，补齐场景阻力与动作细节",
        })
    dim_f = max(0, dim_f)

    total_score = dim_a + dim_b + dim_c + dim_d + dim_e + dim_f
    passed = (len(vetoes) == 0) and (total_score >= min_score)
    deductions = _enrich_deductions(deductions)
    compared_chs = sorted({int(p_no) for p_no, _ in (prev_texts or [])})

    return {
        "chapter_no": chapter_no,
        "title": title_text,
        "score": total_score,
        "min_score": min_score,
        "passed": passed,
        "cn_chars": cn_chars,
        "paragraphs": len(body_lines),
        "dialogue_ratio": round(dlg_ratio, 3),
        "compare_chapters": compared_chs,
        "compare_sources": prev_sources or [],
        "vetoes": vetoes,
        "dimensions": {
            "A_anti_aigc": {"score": dim_a, "max": 20},
            "B_deslop": {"score": dim_b, "max": 15},
            "C_pacing": {"score": dim_c, "max": 15},
            "D_variety": {"score": dim_d, "max": 15},
            "E_fanqie_4checks": {
                "score": dim_e,
                "max": 25,
                "sub": {"persona": e1, "villain_iq": e2, "agency": e3, "supporting": e4},
            },
            "F_outline_hook": {"score": dim_f, "max": 10},
        },
        "deductions": deductions,
    }


def format_score_report(rep: dict[str, Any], verbose: bool = True) -> str:
    """格式化单章评分报告。"""
    status = "PASS (通过)" if rep["passed"] else "FAIL (打回重写)"
    dims = rep["dimensions"]
    e_sub = dims["E_fanqie_4checks"]["sub"]
    dim_line = (
        f"A措辞:{dims['A_anti_aigc']['score']}/20 | "
        f"B去旁白:{dims['B_deslop']['score']}/15 | "
        f"C节奏:{dims['C_pacing']['score']}/15 | "
        f"D反套路:{dims['D_variety']['score']}/15 | "
        f"E四大必查:{dims['E_fanqie_4checks']['score']}/25"
        f"(人设{e_sub['persona']}/反派{e_sub['villain_iq']}/主动{e_sub['agency']}/配角{e_sub['supporting']}) | "
        f"F钩子:{dims['F_outline_hook']['score']}/10"
    )
    head = (
        f"[本地规则门禁] 第{rep['chapter_no']}章《{rep.get('title') or '未命名'}》 -> "
        f"{rep['score']}/100 分（及格线 {rep['min_score']}）｜纯汉字 {rep['cn_chars']} 字｜"
        f"对话占比 {rep.get('dialogue_ratio', 0):.0%}｜{status}"
    )
    out = [head, f"  分项：{dim_line}"]
    if rep.get("compare_sources"):
        src_parts = [f"第{s['no']}章({s['source']})" for s in rep["compare_sources"]]
        out.append(f"  对比章节：{'、'.join(src_parts)}")
    elif rep.get("compare_chapters"):
        out.append(f"  对比章节：第{'、'.join(map(str, rep['compare_chapters']))}章")
    if rep["vetoes"]:
        out.append("  【一票否决红线】")
        for v in rep["vetoes"]:
            out.append(f"    ✗ [{v['code']}] {v['message']} -> 修正：{v['fix']}")
    if verbose and rep["deductions"]:
        out.append("  【扣分证据与重写处方】")
        for d in rep["deductions"]:
            meta_parts: list[str] = []
            if d.get("lines"):
                meta_parts.append("行号:" + ",".join(f"L{n}" for n in d["lines"]))
            if d.get("compare_chapters"):
                meta_parts.append("对比:第" + "、".join(map(str, d["compare_chapters"])) + "章")
            meta_str = f"（{' ｜ '.join(meta_parts)}）" if meta_parts else ""
            rule_tag = f"{d['dim']}/{d['rule']}" if d.get("rule") else d["dim"]
            out.append(f"    - ({d['points']}分) [{rule_tag}]{meta_str} {d['reason']} -> {d['fix']}")
    return "\n".join(out)


def build_rewrite_instructions(rep: dict[str, Any]) -> str:
    """将未达标报告转化为喂给重写智能体的精确处方。"""
    lines = [
        f"上一稿质量评分为 {rep['score']}/100（未达及格线 {rep['min_score']} 分，或触发一票否决红线），必须整章重写：",
    ]
    for v in rep.get("vetoes", []):
        lines.append(f"- 【红线必改·{v['code']}】{v['message']}。指令：{v['fix']}")
    for d in rep.get("deductions", []):
        lines.append(f"- 【扣分修正（{d['points']}分）】{d['reason']}。指令：{d['fix']}")
    lines.append(
        "- 遵守本书字数与设定规则。写清角色选择、可见后果和对手的处境。"
    )
    return "\n".join(lines)
