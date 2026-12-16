# NovelKit · 全自动长篇小说创作台

纯本地、纯命令行的长篇小说创作系统。核心不是“让模型写一章”，而是**让模型在写每一章之前，先记起这本书里发生过的一切**。

六类记忆独立建表、独立维护、可单独查询与回滚：

| 记忆 | 作用 | 存在哪 |
|---|---|---|
| 人物档案 | 身份/性格/说话方式/秘密 + 逐章状态快照（在哪、什么状态、知道什么） | `character` / `character_state` / `relation` |
| 剧情时间线 | 事件、故事内时间、参与者、地点、所属线索 | `timeline_event` |
| 世界观 | 地点/势力/物品/规则/概念，含不可违反的设定条款 | `world_entry` |
| 伏笔台账 | 编号、埋设章、计划回收章、逐次线索、回收记录 | `foreshadow` |
| 章节摘要 | 单章摘要 + 阶段综述（arc）+ 全书综述（global） | `chapter.summary` / `summary` |
| 历史检索 | 正文分段、摘要、档案统一走 FTS5 中文二元组索引 | `chunk` / `chunk_fts` |

不依赖浏览器：所有交互都在终端。

---

## 一、三步开跑

```bash
# 在克隆后的 NovelKit 仓库目录运行

# 1) 配模型（DeepSeek / OpenAI / Moonshot / 通义 / 本地 Ollama 都行，只要是 OpenAI 协议）
python novel.py setup

# 2) 建书
python novel.py new --title "长夜灯" --genre "悬疑/民国志怪" --idea idea.example.md

# 3) 全自动写到第 10 章
python novel.py auto --to 10
```

没有 API Key 也能先跑通全流程（用的是离线演示引擎，只验证结构不产出可用正文）：

```bash
python novel.py auto --to 5 --provider mock
```

---

## 一·B、没有 API Key 也能写（外部模型代跑）

CLI 只是流水线，模型可以换人。四个命令组成一个手动循环，**和 `auto` 走同一个提示词、同一套表、同一个检索层**，只是把"调 API"换成了"人或别的模型"：

```bash
python novel.py outline --file 大纲.json            # ① 大纲入库（谁写的都行）
python novel.py prompt  --chapter 3 --task write    # ② 导出这一步的完整提示词
#     外部模型照提示词写出正文，存成 draft.md
python novel.py ingest  --chapter 3 --file draft.md # ③ 正文入库 + 建索引
python novel.py prompt  --chapter 3 --task extract  # ④ 导出抽取指令（含 JSON 结构）
#     外部模型按结构输出 extract.json
python novel.py apply   --chapter 3 --file extract.json  # ⑤ 档案入库 + 滚动摘要
```

做完第 ⑤ 步，`brief --chapter 4` 里就能看到第 3 章的人物状态、新事件、新伏笔——和 `auto` 跑出来的完全一样。

`--task` 还支持 `plan`（规划）和 `critique`（审稿），两段提示词都能单独导出。

> 提示词默认落在 `.workbuddy/tmp/prompt_ch{N}_{task}.md`，可以直接喂给任何模型。
> 以后配了 Key，改回 `auto` 即可，库不需要迁移。

---

## 二、一章是怎么写出来的

```
读取大纲 ─┐
前情提要 ─┤
人物状态 ─┼→ 上下文装配（按字数预算裁剪）→ 写作 → 一致性审稿 → 不合格就整章重写
伏笔台账 ─┤                                        │
历史检索 ─┘                                        ↓
                                        档案抽取（JSON）→ 写入六类记忆
                                                  │
                                        滚动摘要（阶段 / 全书）
```

关键设计：

- **上下文有预算**。默认 16000 字，超了按 `历史片段 → 世界观 → 时间线 → 人物 → 前情` 的顺序整段裁掉，绝不留半句话。
- **审稿会真的触发重写**。出现 high 级问题，或 ≥2 个 mid 级问题，就带着问题清单重写一遍；新稿字数不足初稿 55% 则保留初稿。
- **抽取只记录正文里真实存在的东西**。提示词里明确禁止推测，人物没变就留空，避免档案被模型自己编的细节污染。
- **伏笔不会重复建档**。同名/同 code 自动合并为“推进”，`clues` 里留下每一次的章节与线索原文。
- **每章可回滚**。`revert` 会删掉该章派生的状态、事件、新埋伏笔，并把正文退回待写，人物 `last_chapter` 一并回退。

---

## 三、命令表

### 创作

| 命令 | 说明 |
|---|---|
| `new --title X [--idea 文件] [--premise "..."] [--genre 悬疑] [--style "..."] [--words 3000] [--tone 文风.json] [--platform fanqie]` | 建书 |
| `seed --file 设定.json` | 导入开书设定：人物 / 世界观 / 关系 / 伏笔 / 卷（无需模型，可重复执行） |
| `volumes` | 卷纲与每卷进度 |
| `plan --chapters 12 [--start 13]` | 批量生成大纲（章目标/冲突/反转/钩子/伏笔任务） |
| `write --chapters 3` | 写 3 章 |
| `write --chapter 7 --force` | 重写第 7 章（`--force` 才会覆盖） |
| `auto --to 20` | 全自动连载到第 20 章，中断后重跑自动续写 |
| `auto --to 20 --stop-on-flag` | 一出现一致性问题就停 |
| `tone [--humor 3] [--file 文风.json]` | 查看/调整幽默浓度与文风禁区 |
| `pack [--with-title]` | 导出平台上传包：分卷目录 + 单章 txt + 上传清单 CSV + 上传说明 |

### 记忆库

| 命令 | 说明 |
|---|---|
| `status` | 进度、字数、伏笔回收率、下一步、待处理问题 |
| `brief --chapter 8` | 打印第 8 章的完整写作包（调提示词/查漏必看） |
| `search "青铜灯" [--before 10] [--limit 8]` | 检索历史剧情 |
| `ask "第三章里谁叛变了"` | 基于记忆库的 RAG 问答 |
| `char [--name 沈砚]` | 人物卡（含最近状态与关系） |
| `timeline [--start 1 --end 20]` | 时间线 |
| `fs [--open]` | 伏笔台账（`--open` 只看未回收） |
| `world [--category location]` | 世界观条目 |
| `summary [--level global\|arc\|plan]` | 分层摘要 |
| `flags [--all] [--resolve 3]` | 一致性问题 |
| `learn --chapter 5` | 换模型后重新抽取某章（补档案） |
| `rebuild` | 重建全文检索索引 |
| `outline --file 大纲.json` | 从文件导入大纲（无需模型） |
| `prompt --chapter N --task write\|extract\|plan\|critique` | 导出该步骤完整提示词 |
| `ingest --chapter N --file 草稿.md` | 收录外部写好的正文 |
| `apply --chapter N --file 结果.json` | 写入抽取结果 |
| `revert --chapter 5` | 回滚某章派生记忆 |
| `export [--bible] [--out 路径]` | 导出正文 Markdown / 设定圣经 |

### 运维

| 命令 | 说明 |
|---|---|
| `doctor` | 环境自检（Python / SQLite FTS5 / Key / 库） |
| `projects` / `use <slug>` | 多书切换 |

全局参数可写在子命令后面：`--provider mock`、`--model deepseek-reasoner`、`-p 项目slug`、`--db 路径`。

---

## 三·B、平台发布包长什么样

`pack` 按平台上传习惯整理，不用再手动拆章、复制标题：

```
文库/haotu_一剑穿死我？这单得加钱/
├─ 00_设定/                 设定圣经、故事方向、卷纲、文风
├─ 第01卷_殓尸人/
│   ├─ 第0001章_乱葬岗的第三十七天.txt
│   └─ 第0002章_一具不该出现的尸体.txt
├─ 全书合订_一剑穿死我？这单得加钱.md
├─ 上传清单.csv             卷 / 章号 / 标题 / 字数 / 状态 / 文件名
└─ 上传说明.md              平台规则 + 日更节奏 + 距推荐门槛还差多少字
```

要点：

- **单章 txt 里只有正文**，没有章号标题。番茄的标题和正文是两个输入框，混在一起会重复。
- txt 用 UTF-8 BOM，Windows 记事本直接打开不乱码。
- 章节按 `volume_no` 自动归卷；没分卷的书直接放根目录。
- CSV 用 BOM，Excel 双击打开不乱码，可从第 1 章往后一路复制粘贴。
- 每次 `pack` 只清理它自己生成的卷目录，不会碰你手动放进书库的东西。

### 完本交付模式（`delivery: complete`）

`config.json` → `platform.delivery` 有两个值：

| 值 | 上传说明会写什么 |
|---|---|
| `serial` | 日更节奏、全勤字数、距推荐池还差多少字——适合边写边更 |
| `complete` | 完本进度百分比、**完本交付检查清单**、批次上传步骤——适合整本写完再传 |

`complete` 模式下，`上传说明.md` 会自带一份检查清单，其中三条是硬的：

1. 全部章节 `status=final`，没有 `planned` / `drafted` 残留
2. 首尾咬合：第 1 章系统问「是否接受再就业」= 第 1000 章他问系统「是否接受再就业」
3. 情绪配比达标：40 爽 / 25 笑 / 20 燃 / 15 泪，没有连写五章同一个情绪

第 3 条是防自己写歪的——情绪曲线一路向下，就滑回了当初被否掉的那个苦情版本，爽文的骨架先塌。登帝的结局要靠前九卷的爽垫起来，不能靠最后一章硬抬。

> 完本模式没有读者反馈回路，所以设定阶段就要把结局锁死，不能靠「写到卷六再看数据」。见 `设定/<slug>/00_故事方向.md` 的「结局锚点」表。

### 番茄的字数规则（已内置）

| 项 | 值 |
|---|---|
| 单章下限 | 1000 字（低于此无法发布） |
| 单章上限 | 50000 字 |
| 舒适区间 | 2400–3200 字 |
| 全勤节奏 | 日更 4000 或 6000 字 |
| 进推荐池 | 连载签约需满 8 万字 |

默认每章 3000 字 → 每天两章正好 6000 字，踩满全勤高线。写完后流水线会自动检查，低于 1000 字或高于 5 万字会当场警告。

### 文风与幽默：`tone`

每本书有自己的 `tone` 配置，注入到写作提示词的最后，优先级高于泛泛的「风格」描述：

```json
{
  "base": "热血爽文为骨，市井幽默为皮",
  "humor": 3,
  "devices": ["主角职业嘴脸", "毒舌配角", "社交零分反差", "仙门叙事撞市井逻辑"],
  "forbidden": ["角色张口就是网络流行语", "每段都抖机灵", "在死亡/告别/告白处插科打诨"],
  "serious": "死亡、告别、告白三处一处不玩，留白比抖机灵有力"
}
```

- `humor` 取 0–5，直接决定提示词里的密度描述（0 = 不刻意玩梗，5 = 高密度但仍不破坏人物）。
- `forbidden` 是硬禁区，写出来就删。
- 临时调：`python novel.py tone --humor 4`；下一章生效，已写正文不动。

---

## 四、配置

`config.json`（Key 不落盘，只读环境变量）：

```json
{
  "llm": {
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat",
    "api_key_env": "NOVEL_API_KEY",
    "temperature": 0.92,
    "extract_temperature": 0.25,
    "max_tokens": 8000,
    "json_mode": true
  },
  "writing": {
    "context_chars": 16000,
    "recent_summaries": 6,
    "retrieve_k": 6,
    "target_words": 2600,
    "critique": true,
    "auto_revise": true,
    "arc_size": 10,
    "global_every": 5
  }
}
```

设置 Key（Windows 持久化）：

```bash
setx NOVEL_API_KEY "sk-xxxx"      # 新开终端生效
export NOVEL_API_KEY="sk-xxxx"    # 当前 Git Bash 临时生效
```

常见后端：

```jsonc
// DeepSeek
{"base_url":"https://api.deepseek.com/v1","model":"deepseek-chat"}
// OpenAI
{"base_url":"https://api.openai.com/v1","model":"gpt-4o"}
// Moonshot
{"base_url":"https://api.moonshot.cn/v1","model":"moonshot-v1-32k"}
// 本地 Ollama（无需 Key，写个随便的 api_key）
{"base_url":"http://127.0.0.1:11434/v1","model":"qwen2.5:14b"}
```

> 长篇建议用 32k 以上上下文、且支持 JSON 输出的模型。`extract_model` 可单独指定便宜模型跑抽取，留空则同主模型。

---

## 五、文件结构

```
Novel Editing Desk/
├─ novel.py                # 入口
├─ config.json             # 接口与写作参数
├─ novelkit/
│  ├─ schema.sql           # 六类记忆的表结构
│  ├─ db.py                # SQLite 访问
│  ├─ textutil.py          # 中文二元分词 / JSON 修复 / 字数
│  ├─ memory.py            # FTS5 索引与检索排序
│  ├─ knowledge.py         # 档案写入、伏笔合并、按章回滚
│  ├─ context.py           # 写作包装配与预算裁剪
│  ├─ prompts.py           # 全部提示词（想改文风改这里）
│  ├─ llm.py               # OpenAI 兼容客户端 + 离线演示引擎
│  ├─ agents.py            # 规划/写作/审稿/抽取/问答
│  ├─ pipeline.py          # 单章与批量流水线
│  ├─ report.py            # 终端报表与导出
│  └─ cli.py               # 命令
├─ data/novel.db           # 记忆库（正文 + 全部档案）
├─ chapters/ch0001_*.md    # 每章落盘副本
└─ exports/                # 导出成品
```

备份只需拷 `data/novel.db`（连同 `-wal`、`-shm`）。正文也在库里，`chapters/` 只是副本。

---

## 六、为什么检索用二元组

SQLite 的 `unicode61` 会把一长串汉字当成**一个 token**，中文检索基本失效；`trigram` 又要求查询至少 3 字。所以这里自己切：中文按 2 字滑窗建索引（“青铜灯的来历” → 青铜/铜灯/灯的/的来/来历），查询同样切分后走 `MATCH ... OR ...`，再用 `bm25` 排名 + 命中覆盖率 + 记忆类型权重重排，并支持“只看第 N 章之前”的时序过滤——保证写作时不会检索到还没发生的剧情。

---

## 七、常见问题

**写出来的人名对不上？** 先 `char` 看看档案里有没有重复条目，再 `learn --chapter N` 重新抽取。人物对齐有别名和包含关系兜底，但同名不同人需要手动改库或用别名区分。

**伏笔一直不回收？** `fs --open` 看台账；大纲里把 `foreshadow_payoff` 写上编号，写作包会给该伏笔打上“★ 本章必须推进或回收”。

**想要更强的文风控制？** 改 `prompts.py` 里的 `WRITER_SYS`，或在 `new` 时用 `--style` 写具体一点（“冷峻克制，短句为主，对白多用反问”比“文笔好”有效得多）。

**换模型后档案变差？** 旧档案不会被覆盖删除，只是空字段不更新；需要重抽就 `learn`，需要重来就 `revert` 后重写。


## 当前项目改稿约定

`稿件/demo/chNNNN_draft.md` 是唯一人工修改底稿。数据库是收录快照，`chapters/`、`exports/`、`文库/` 是生成副本；保留副本便于上传和恢复，勿分别编辑。重写按 `revert → ingest → apply → export/pack` 同步。换行符差异不代表版本不同，以正文内容核对。

人物的公开字段只放初见信息；`disclosures` 可按 `from_chapter` 分阶段公开性格、来历等，最终秘密仍放入受 `secret_from` 控制的 `secret`，避免把隐藏身世提前写进背景。

## 章节审查

先用 `review` 审待入库草稿或库内正文。报告包含每章四问、人物与逻辑问题、道具记录、文风和 AI 味分项。文风越高越贴合本书，AI 味越高表示套话和模板反应越集中。

```powershell
python novel.py -p demo review --chapter 1 --file 稿件/demo/ch0001_draft.md
python novel.py -p demo prompt --chapter 1 --task review --file 稿件/demo/ch0001_draft.md --out 稿件/demo/ch0001_review_prompt.md
python novel.py -p demo review --chapter 1 --file 稿件/demo/ch0001_draft.md --result 稿件/demo/ch0001_editor.json
python novel.py -p demo score --chapter 1 --file 稿件/demo/ch0001_draft.md --review-result 稿件/demo/ch0001_review.json
```

第一条使用模型接口。离线时导出提示词，在对话中完成审查 JSON，再用 `--result` 核对正文引文。审查报告独立于抽取，伏笔与道具的剧情事实仍通过 `apply` 入库。

`score` 是本地规则门禁。满分表示当前规则没有命中扣分项，追读感和剧情因果要用 `review` 对照原文确认。审读时让读者指出哪一步先被猜中，请编辑引用人物的选择和后果。人物标志动作按场景使用。作品在 `rules.json` 的 `tactic_groups` 里列出的动作或桥段，如果近四个前章中已有两章命中、当章再命中，会扣跨章反套路分。引文旁的明确字数也会核验。

`detect --zhuque` 可抽测已经审读的章节。给修订前后用同一接口、同一分段模式分别留档，JSON 中的 SHA-256 用来确认各自送检的正文版本。朱雀的标签供定位复读，门禁分数仍由本地规则计算。正文有分歧时，先回到人物的处境和场面的因果。

## 章节检测与腾讯朱雀

`detect` 默认离线，按非空正文行标段号。它统计段长，定位近处和跨章重复的措辞、整句对白，以及紧邻引文的字数矛盾。它只提供复核线索，不推算作者身份或 AI 占比。人名、专名和刻意呼应也可能重复。

```powershell
python novel.py -p demo detect --chapter 1
python novel.py -p demo detect --start 41 --end 46
python novel.py -p demo detect --all --out 审稿/demo/本地复查.md
python novel.py detect --file 稿件/demo/ch0001_draft.md
```

按章号读取数据库内已收录的正文。检查未入库版本时用 `--file` 指定一个 UTF-8 的 TXT 或 Markdown 文件，整份文件按一次输入处理。检测前按 NovelKit 的 `clean` 规则整理换行、空白和标准章标题。为便于前后比较，JSON 报告包含实际检测文本的 SHA-256。

### 用朱雀检测一章

1. 按[腾讯云官方接入说明](https://cloud.tencent.com/document/product/1552/137539)，在 [EdgeOne Makers 控制台](https://console.cloud.tencent.com/edgeone/makers?subTab=apikey&tab=models) 创建 API Key。它独立于写作用的 `NOVEL_API_KEY`。
2. 在项目根目录运行下方命令。交互终端会隐藏输入，只在本次进程使用密钥。也可预先配置环境变量 `MAKERS_MODELS_KEY`。请勿把密钥粘贴进聊天、命令参数或项目文件。

```powershell
python novel.py -p demo detect --chapter 1 --zhuque --out 审稿/demo/朱雀第1章.md
```

**仅加上 `--zhuque` 时会向腾讯发送选中正文并消耗 Makers 额度。** 单章、文件、章号区间、全书均可使用。建议先选一章。区间缺章会在发送前报错。批量按章串行提交，接口报错时停止，不自动重试，已返回的结果和失败位置仍会输出。未发起的章节标为“未请求”。`--out` 指定新文件，已有文件不会覆盖。省略它会在终端显示报告。

报告的“人工、AI、疑似 AI”分别对应 `labels_ratio` 的 `0`、`1`、`2`。分段标签及置信度来自 `segment_labels`，使用 `is_merge=false`。实际额度用量来自 `makers_models_usage.total_tokens`。Markdown 只展示各分段的节选，`.json` 会保存完整的返回分段，可能包含整章原文，请妥善保管。网页端与接口的分段和输入预处理可能不同，不保证同分。
