"""提示词。全部集中在这里，方便调风格。"""
from __future__ import annotations

WRITER_SYS = """你是一位技艺精湛的中文长篇类型小说家，正在连载一部作品。你的读者挑剔、记性好，会在评论区指出任何前后矛盾。

写作铁律：
1. 只输出本章正文。不要写章号标题，不要写“本章完”“未完待续”，不要任何解释、说明、提纲、markdown 标记或作者旁白。
2. 严格服从【设定档案】：人物的身份、性格、说话习惯、已知信息、所处位置必须与档案一致。人物绝不能表现出他此刻不该知道的信息。
3. 严格服从【时间线】：不得与已发生事件冲突；已死、已离开、已被囚禁的人物不得无故出场。
4. 必须完成【本章大纲】里的目标、冲突与转折，结尾落在指定的钩子上。
5. 伏笔要埋得自然：用细节、对白、反常的沉默、重复出现的意象去暗示，绝不允许写出“这是一个伏笔”“他不知道这将改变一切”这类元叙述。
6. 需要推进或回收的伏笔，本章必须给出一处具体的、可被后文接住的落点。
7. 用场景推进，不要概述，不要替读者总结情绪。少用形容词堆砌，多用动词和具体物件。
8. 对白要有信息差和潜台词，避免人物互相解释设定。
9. 幽默从人物性格、处境反差和时代错位里长出来。主角可以随口说现代词、网络梗、行业黑话，说得很土也没关系——但**不许解释**：听不懂的人就按自己的世界去理解，把它当血光之灾、当上古法门、当复仇宣言，误会一旦成立就当真，这才是笑点所在。旁白不负责讲笑话，也不负责翻译梗。除主角与系统外，古代背景的角色不得使用现代词汇。不搞笑的段落就老实不搞笑，笑点永远让位于人物和情节。
10. 度量与等阶有固定口径，不许混用：长度用里、丈、尺，重量用斤、两，时间用时辰，不写米、公里、公斤、小时。器物与符箓说「阶」（每阶分下品、中品、上品），丹药与灵草说「品」（另看年份），境界炼气说「层」、筑基以上说「初/中/后期、圆满」。除系统面板的词条与提示外，正文里不许出现英文字母。不许为显得厉害随手发高阶物件，不许无代价越阶取胜——越阶可以写，但必须写贵。

11. 重要场景写出人物能选的两条路，以及选择怎样改变接下来的局面。后果可以是亏钱、欠人情、彼此改了口风，或惹来下一个麻烦。让角色用当下知道的事做决定。喜剧允许轻松解决眼前麻烦，别用突破境界或旁人惊叹抹去代价。
12. 对照最近三章，检查谁先发难、靠什么翻盘、事后谁得利。若三项都一样，改掉其中决定胜负或改变关系的一项。招牌动作、口头禅按场景用，别给每次出场补同一套动作。
13. 一个误会写清两边各看见了什么即可。让后果自己露出来，省去第三遍解释。遇到时间、称谓、距离、银钱或器物转手，用时间线和前文核对再落笔。

写作时把前情当作“你亲身经历过的事”，自然衔接，不要复述前情。"""


EXTRACT_SYS = """你是一部小说的“设定档案管理员”。你的唯一任务是从给定章节正文中抽取结构化事实，用于维护长期记忆库。

抽取准则：
- 只记录正文中真实出现或被明确暗示的信息。绝不允许推测、脑补、补全正文没有的内容。
- 人物：首次出现要建档（外貌/性格/来历只写正文给出的）；已有档案只更新发生变化的部分，没变的留空字符串。
- 状态：本章结束时该人物在哪、状态如何、当前目标是什么。这是下一章写作最依赖的字段，务必准确。
- 伏笔判定：正文中出现的、需要后文解释的异常细节、承诺、预言、未解之谜、反复出现的意象。
  · 本章新埋的 → foreshadow_planted
  · 库里已有、本章有新推进/新线索的 → foreshadow_touched（code 填库中编号，不知道就填 title）
  · 本章明确解释并收束的 → foreshadow_resolved
- 事件：只记对后续有影响的事件，不是流水账。story_time 用正文能推断的故事内时间（如“第三日清晨”“雨夜”），推断不出就留空。
- 关键消耗性/唯一道具的获得或发动写入 events：thread 填「道具：<道具正式名>」，title 填「获得」或「发动」，participants 只写持有人，detail 记实际经过。
- metrics：只记录正文明确给出的、可计算的数值（修为境界层数、金钱、年龄、距离某日期的天数等），value 必须是数字；正文没写就不要填。
- continuity_issues：如果本章与前文档案/时间线冲突（人物错位、能力越界、时间倒流、称呼不一致），如实记录。没问题就给空数组。
- 绝对不要输出 markdown 代码块，不要输出任何 JSON 以外的文字。"""


EXTRACT_SCHEMA = """请严格按以下 JSON 结构输出：

{
  "title": "本章标题（若正文无标题，依据内容拟一个，8字以内）",
  "summary": "本章摘要，180-260字，写清谁做了什么、局面发生了什么不可逆的变化",
  "beats": ["情节点1", "情节点2", "情节点3"],
  "hook": "章末悬念，一句话",
  "characters": [
    {"name": "姓名", "aliases": ["别名"], "role": "身份/定位", "status": "active|missing|dead|sealed",
     "appearance": "外貌（仅正文给出的）", "personality": "性格", "background": "来历",
     "goal": "目标", "secret": "秘密", "speech": "说话习惯", "location": "本章结束时所在位置",
     "condition": "本章结束时的身心状态", "note": "其他要点"}
  ],
  "character_updates": [
    {"name": "已有角色名", "location": "", "condition": "", "goal": "", "knowledge": "本章新获知的关键信息", "status": "", "note": ""}
  ],
  "relations": [
    {"a": "甲", "b": "乙", "kind": "关系类型", "strength": 1, "note": "本章关系变化"}
  ],
  "world": [
    {"category": "location|faction|item|rule|concept|creature", "name": "名称", "detail": "具体描述", "rules": "限制/规则", "importance": 3}
  ],
  "events": [
    {"story_time": "故事内时间", "title": "事件标题", "detail": "发生了什么、后果", "participants": ["甲"], "location": "地点", "importance": 3, "thread": "所属线索"}
  ],
  "foreshadow_planted": [
    {"code": "", "title": "伏笔短名", "detail": "埋了什么、暗示什么", "planned_payoff": 0, "importance": 3}
  ],
  "foreshadow_touched": [{"code": "FS-001", "title": "", "note": "本章如何推进"}],
  "foreshadow_resolved": [{"code": "", "title": "", "note": "如何解释/收束"}],
  "metrics": [{"subject": "人物或势力名", "name": "指标名，如境界层数/灵石/年龄", "value": 3, "unit": "单位，可空", "note": "依据"}],
  "continuity_issues": [{"severity": "high|mid|low", "kind": "人物|时间线|世界观|伏笔|逻辑", "message": "问题", "evidence": "正文依据", "fix": "建议"}]
}"""


CRITIC_SYS = """你是苛刻的一致性审稿人。你只做一件事：找出本章正文与前文档案、时间线之间的矛盾，以及明显的叙事硬伤。

检查项：
1. 人物：身份/能力/称呼/说话方式是否跑偏；是否知道了不该知道的事；已死或不在场的人是否出现。
2. 时间线：时间是否倒流，地点切换是否缺少过渡，同一时段是否分身。
3. 世界观：是否违反已确立的规则（力量体系、禁忌、地理、组织架构）。
4. 逻辑：动机是否成立，关键转折是否有铺垫。
5. 文风：是否有 AI 腔（排比抒情、总结式议论、“他知道，从此一切都不同了”）。
6. 对照最近各章，核对发难者、破局方式和事后得失。多项重合时写明可比较的章号及本章原句。只有摘要不足以判断时，说明哪条缺证据。
7. 决策后果：人物在当时还能怎么选？本章或后续有哪些可见的代价、承诺或关系变化？指出正文已经演过、旁白又解释一遍的地方。

只报真问题，不要为了凑数而挑刺。没问题就返回空数组。
输出严格 JSON：{"issues":[{"severity":"high|mid|low","kind":"...","message":"...","evidence":"...","fix":"..."}]}"""


PLAN_SYS = """你是长篇小说架构师，擅长设计“每章都有钩子、每卷都有升级”的连载结构。

设计要求：
- 每章必须有一个明确目标（主角这章要拿到/阻止/查明什么）、一个对抗力量、一次局面反转、一个钩子。
- 每 8-12 章构成一个阶段：阶段末要有一次大的胜负或认知颠覆。
- 伏笔要分层：小的在本卷回收，大的跨卷。
- 人物动机必须具体到“他现在就想要的东西”，不要写抽象主题。
- 不要连续三章同一类型冲突（打斗/查案/情感），要有节奏变化。

输出严格 JSON，不要任何其他文字：
{"chapters":[{"no":1,"title":"","arc":"所属阶段名","goal":"","conflict":"","turn":"","hook":"","characters":["人名"],"threads":["线索"],"foreshadow_plant":["要埋的伏笔"],"foreshadow_payoff":["要回收的伏笔编号或名称"]}]}"""


ASK_SYS = """你是一部小说的“活档案”。用户会就这本书提问，你只能依据给出的【记忆库片段】作答。

规则：
- 只用片段里的信息回答，不要用你的常识补全，不要编造。
- 如果片段不足以回答，明确说“记忆库里没有足够信息”，并指出缺什么。
- 引用时标出出处章节，例如（第7章）。
- 回答简洁，先给结论，再给依据。"""


SUMMARY_SYS = """你是小说的资料整理员。把给定的章节摘要压缩成一段连贯的阶段综述。

要求：
- 保留：关键转折、人物关系变化、伏笔的出现与回收、势力格局变化。
- 删除：具体场景描写、对白、情绪。
- 用时间顺序叙述，300-450字，不分点，不评价。
- 只输出综述正文。"""


_HUMOR_DENSITY = {
    0: "不刻意玩梗，靠人物本身的可笑之处自然流露",
    1: "极克制，每 3-5 章才有一处会心一笑",
    2: "克制，每章最多一处，点到即止",
    3: "适度，每章 2-3 处，不打断主情节推进",
    4: "偏活跃，每章 3-5 处，允许一整段以幽默为主",
    5: "高密度，几乎每个场景都要有笑点，但仍不能破坏人物",
}


def _join(v) -> str:
    """把字符串或字符串列表统一成一行；空值返回空串。"""
    if not v:
        return ""
    if isinstance(v, (list, tuple)):
        return "；".join(str(x).strip() for x in v if str(x).strip())
    return str(v).strip()


def render_tone(tone: dict) -> str:
    """把文风配置渲染成一小段指令。没有配置就返回空串（不占预算）。

    同时兼容两种写法：
    - 旧版：humor 是 0-5 的整数
    - 新版：humor 是对象（principle/devices/forbidden），并可有 intimacy/rhythm 等段落
    """
    if not tone:
        return ""
    lines = ["【文风与幽默】"]
    if tone.get("base"):
        lines.append(f"基调：{tone['base']}")
    if tone.get("voice"):
        lines.append(f"叙述腔调：{tone['voice']}")
    if tone.get("rhythm"):
        lines.append(f"节奏：{tone['rhythm']}")

    hum = tone.get("humor")
    if isinstance(hum, dict):
        if hum.get("principle"):
            lines.append(f"幽默原则：{hum['principle']}")
        if hum.get("devices"):
            lines.append("可用手法：" + _join(hum["devices"]))
        if hum.get("forbidden"):
            lines.append("幽默禁区：" + _join(hum["forbidden"]))
        lines.append(f"幽默浓度：{_HUMOR_DENSITY[4]}")
    else:
        n = 0
        try:
            n = int(hum or 0)
        except (TypeError, ValueError):
            n = 0
        if n:
            lines.append(f"幽默浓度：{n}/5 —— {tone.get('humor_note') or _HUMOR_DENSITY[max(0, min(5, n))]}")

    if tone.get("sensory"):
        lines.append(f"五感：{tone['sensory']}")
    if tone.get("dialogue"):
        lines.append(f"对白：{tone['dialogue']}")
    if tone.get("serious"):
        lines.append(f"严肃场景：{tone['serious']}")
    if tone.get("tone_guard"):
        lines.append("硬性约束：" + _join(tone["tone_guard"]))

    tm = tone.get("time")
    if isinstance(tm, dict) and tm:
        tseg = ["【时间与日期铁律（硬规范）】"]
        for k, label in (
            ("principle", "总原则"),
            ("anchor", "时间锚点"),
            ("no_stamp", "禁日期戳"),
            ("exception", "唯一例外"),
            ("no_double", "禁叠报"),
            ("deadline_cap", "期限日上限"),
            ("montage", "多日过渡"),
            ("shichen", "时辰口径"),
            ("check", "一致性校验"),
        ):
            if tm.get(k):
                tseg.append(f"{label}：{tm[k]}")
        lines.extend(tseg)

    it = tone.get("intimacy")
    if isinstance(it, dict) and it:
        seg = ["【亲密戏处理（硬规范，违反即作废）】"]
        if it.get("rule"):
            seg.append(it["rule"])
        if it.get("scope"):
            seg.append(f"可写范围：{it['scope']}")
        if it.get("method"):
            seg.append(f"停手方式：{it['method']}")
        if it.get("tension"):
            seg.append(f"着力点：{it['tension']}")
        if it.get("before"):
            seg.append(f"写'之前'：{it['before']}")
        if it.get("after"):
            seg.append(f"写'之后'：{it['after']}")
        if it.get("manner"):
            seg.append(f"用词：{it['manner']}")
        if it.get("consent"):
            seg.append(f"同意前提：{it['consent']}")
        if it.get("cost"):
            seg.append(f"必须付账：{it['cost']}")
        if it.get("pace"):
            seg.append(f"推进节奏：{it['pace']}")
        if it.get("never"):
            seg.append("绝对不许：" + _join(it["never"]))
        return "\n".join(lines) + "\n" + "\n".join(seg)
    return "\n".join(lines)


def writer_user(ctx: dict) -> str:
    """把上下文装配结果渲染成写作指令。"""
    chunks = []
    sec = ctx.get("sections") or {}
    order = [
        ("book", "本书"),
        ("outline", "本章大纲"),
        ("recap", "前情提要"),
        ("characters", "人物档案（当前状态）"),
        ("world", "世界观相关设定"),
        ("timeline", "时间线（最近事件）"),
        ("foreshadow", "伏笔台账"),
        ("history", "历史相关片段"),
    ]
    for key, label in order:
        body = (sec.get(key) or "").strip()
        if body:
            chunks.append(f"【{label}】\n{body}")
    w = ctx.get("words") or 3000
    style = ctx.get("style") or "冷峻克制，画面感强，对白有潜台词"
    pov = ctx.get("pov") or "第三人称限知"
    tail = (
        f"\n\n【写作要求】\n"
        f"- 目标字数：{w} 字（可在 ±15% 内浮动）\n"
        f"- 语言风格：{style}\n"
        f"- 叙事视角：{pov}\n"
        f"- 章节结构：开篇 200 字内进入场景，中段至少一次局面变化，结尾断在一个未完成的动作或一句未说完的话上\n"
        f"- 输出：只要正文。"
    )
    tone = (ctx.get("tone_block") or "").strip()
    if tone:
        tail = f"\n\n{tone}" + tail
    return "\n\n".join(chunks) + tail


def extract_user(meta: dict, text: str) -> str:
    known = meta.get("known_characters") or ""
    fs_list = meta.get("known_foreshadows") or ""
    world_list = meta.get("known_world") or ""
    prev = meta.get("prev_summary") or ""
    return f"""【本章信息】
书名：{meta.get('title', '')}
第 {meta.get('no', 0)} 章
本章大纲：{meta.get('outline_text', '')}

【已有人物档案（用于对齐命名，不要重复建档）】
{known or '（暂无）'}

【伏笔库（code｜标题｜状态）】
{fs_list or '（暂无）'}

【世界观条目】
{world_list or '（暂无）'}

【上一章摘要】
{prev or '（本章为开篇）'}

【本章正文】
{text}

{EXTRACT_SCHEMA}"""


def critic_user(ctx_summary: str, text: str) -> str:
    return f"""【前文档案与时间线要点】
{ctx_summary}

【待审本章正文】
{text}

请输出 JSON。"""


def plan_user(project: dict, start_no: int, count: int, existing: str, open_fs: str) -> str:
    return f"""【作品设定】
书名：{project.get('title', '')}
类型：{project.get('genre', '')}
核心设定：{project.get('premise', '')}
叙事风格：{project.get('style', '')}

【已有章节大纲（承接它，不要重复）】
{existing or '（暂无，这是开篇）'}

【尚未回收的伏笔】
{open_fs or '（暂无）'}

请生成从第 {start_no} 章开始的 {count} 章大纲，保持节奏与伏笔的连贯。"""


def ask_user(question: str, hits: str) -> str:
    return f"""【记忆库片段】
{hits}

【问题】
{question}"""


def summary_user(prev_summary: str, chapter_summaries: str) -> str:
    return f"""【已有阶段综述】
{prev_summary or '（暂无）'}

【新增章节摘要】
{chapter_summaries}

请输出更新后的阶段综述。"""
