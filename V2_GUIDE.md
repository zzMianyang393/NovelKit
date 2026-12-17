# NovelKit V2 创作流程（第一批）

V2 自动流程：章节大纲 → 剧情候选及选型 → 人物行动与场景构思 → 正文 → 编辑及读者双审 → 静态红线 → 有限修订与复审 → 现有保存和抽取流程。

OpenAI 兼容模型默认启用；离线 mock 和其他自定义模型适配器默认仍使用旧流程。
可在本地 config.json 的 writing 对象中设置（保留其余配置）：

    "creative_v2": true,
    "creative_min_style": 6,
    "creative_min_reader": 7,
    "creative_max_repairs": 2

creative_v2=false 恢复 V1；V2 始终进行双审，不以旧 critique 开关跳过验收。auto_revise=false 时遇阻断问题直接停止。静态评分的普通扣分仅记录，红线仍阻断。6/7 是暂定模型评审阈值，并非文学质量已达标的证明。

运行命令保持不变：python novel.py auto --to 10（请根据当前进度调整目标章节）。

候选方案、正文版本、审核结果、修订类型及失败原因以 action=creative_v2 写入本地 SQLite run_log（detail 为 JSON）。候选稿不属于正式正文；accepted 表示验收通过，而非后续保存或记忆抽取已完成。旧数据库无需迁移。请勿将含未发布正文的数据库推送到公开仓库。

本阶段仅实现章节级创作决策和质量循环，不包含独立人物认知库、知识案例 RAG、跨章验收、自动从候选检查点续写或经验反馈训练。外部模型代跑的 prompt/ingest/apply 路径仍为旧流程。

测试：python -m unittest discover -s tests -v。V2 专项测试使用确定性模型替身，不能替代真实模型写作和人工盲测。

## 第二批：作者审美、创作案例与修订经验

新增本地 SQLite 表 craft_case（首次写入资料时创建，不修改旧表）。所有新案例、作者审美档案及修订经验初始状态均为 pending。

```bash
# 分析有权使用的参考小说片段，需要配置真实模型；每次100至12000字符
python -m novelkit.craft_memory --project YOUR_SLUG analyze reference.txt
# 也可导入人工总结的 JSON，不需要模型
python -m novelkit.craft_memory --project YOUR_SLUG import examples/craft_cases.example.json
python -m novelkit.craft_memory --project YOUR_SLUG list
python -m novelkit.craft_memory --project YOUR_SLUG approve 1
python -m novelkit.craft_memory --project YOUR_SLUG reject 2
python -m novelkit.craft_memory --project YOUR_SLUG retire 1
```

每本书最多一个生效作者档案。经批准的案例根据章节大纲、题材、标签及中文二元组匹配，进入策划、正文生成与章节重构提示；原始引文留在本地用于审核，不随案例检索发送。默认最多4个相关案例、约2400字符资料预算；可用 writing.craft_case_limit 和 writing.craft_context_chars 调整。

V2 修订后复审通过，会从已消失的问题类别提取待批准经验。批准前检查来源章节已经保存且正文哈希一致；如果后来重写该章，旧经验自动停止参与检索。未来章节的经验不得泄露给较早章节。这里的复审不是独立因果证明，仍需人工确认后才能复用。不会自动批准、不会训练模型、不会上传本地数据库。

本阶段属于语义分析加本地关键词检索，并非向量数据库或全自动自我学习。尚未收集真实人工偏好数据、未测真实写作质量。

## 第三批：人物认知、因果与跨章验收

OpenAI兼容模型的V2流程默认开启两项新能力。其他适配器可通过本地config.json的writing对象显式开启：

    "story_state_v2": true,
    "story_context_chars": 3000,
    "arc_review_v2": true,
    "arc_review_every": 5

认知抽取以通过审稿的候选正文为来源，将事件、人物认知和逐字证据分别记录在run_log的story_state_v2项；只有正文已入库且哈希匹配的先前章节才进入后续上下文。认知状态区分confirmed、heard、suspected、mistaken、unknown；没有记录不等于人物不知情。事件因果仅可引用提供的既有事件或本章较早事件。当前为单模型结构化抽取和证据检查，不是独立人物模拟，也不证明模型对引文的语义解释正确。

每个5章边界（可配置2至10章）审核连续完整正文，绑定各章标题与正文版本。第5章等边界候选稿必须通过才能保存；开始第6章等后续章节前也检查上一完整窗口（同版本通过报告复用，修改后重审）。有重大问题、格式/证据无效、窗口缺章时停止，不擅自改写历史章节。失败稿仍保留在creative_v2日志。审查结论和待兑现期待保存在arc_review_v2日志。跨章审核目前不自动重构大纲，也不会自动修复历史章节；旧书此前章节尚无结构化认知记录，不自动回填。较早窗口的历史修改目前不会自动触发全书重审。

本阶段新增8项离线回归测试；真实模型的抽取准确率、跨章评审可靠性以及长篇检索性能仍待实际验证。

## 第四批：动态大纲、剧情重构与检查点恢复

OpenAI兼容模型的V2自动流程默认启用；可在本地config.json的writing对象调整：

    "checkpoint_v2": true,
    "creative_replan_v2": true,
    "dynamic_outline_v2": true,
    "dynamic_outline_count": 5

每次阶段审核通过后，在下一阶段第一章创作之前，系统根据阶段总结、尚待兑现的读者期待以及现有大纲，决定是否调整未来1至5章的目标、冲突、转折和钩子。只允许修改尚未写正文的planned章节；保留其他大纲字段、标题、卷号和剧情弧。提交时重新检查来源正文和未来大纲的版本，变更前后及理由保存在outline_adapt_v2日志。同一阶段版本只自动调整一次，之后的人工编辑不会被反复覆盖。

如果单章审稿判定剧情、逻辑、重复、节奏、追读意愿等结构性问题，系统可重新生成剧情方案而非仅润色。当前候选章导致的跨章高风险问题也可进入重构循环，重构后必须重新执行单章和跨章审查；历史已保存章节存在高风险问题时仍停止，避免擅自覆盖。修复预算沿用creative_max_repairs，不无限循环。

creative_checkpoint表按项目和章节保存最近完成的planned、draft、assessed、accepted状态；API中断或超时后重新运行原write/auto命令，可以复用相同版本的检查点。正文、大纲、上下文、参考知识、模型参数或创作配置改变后不再复用旧检查点。无效方案、不可修复的质量问题等终止性失败标为closed，不自动视为通过。--force不复用检查点。正文提交与检查点清理在同一SQLite事务内完成，提交前检查前文及本章版本以防并发覆盖。

已完成的单次审核组合可以复用；组合审核中途失败会重跑该组合，不提供逐Token恢复。新方案写作过程中中断可能重做该轮修复。仍沿用原有正文保存后记忆抽取的恢复机制。尚不具备全局并发调度、历史多章自动重构、完整读者期待台账或真实模型质量验证。

本阶段新增12项离线测试；全部109项通过。测试使用模型替身与干净项目副本，不上传真实小说、密钥或本地数据库。

## 第五批：外部 AI 代跑、任务模型路由和用量记录

外部模型代跑不再必须使用旧的 prompt/ingest/apply 路径。新增文件交换桥接，运行真正的 V2 流水线，不需要 API Key：

```bash
python -m novelkit.external --project YOUR_SLUG --to 10
```

程序会执行到下一次需要模型响应的位置，然后以退出码75暂停；最后一行JSON包含status=waiting及request/response文件路径。Codex、WorkBuddy等外部客户端读取request文件中的messages，执行该任务，将返回内容写入指定response文件：

```json
{"request_id":"从请求文件原样复制","content":"模型实际返回的正文或JSON字符串"}
```

JSON任务的content也可直接写入JSON对象或数组。保存响应后重复同一运行命令，直到status=complete（退出码0）或status=blocked（退出码1）。不要伪造审核结果，也不要直接改数据库以跳过审核。请求与响应按数据库路径、项目、session、章节、任务、实际提示词和模型标签绑定；已有响应可以复用，修改提示词或路由产生新请求。需要重新向模型发出请求时可使用新的--session。默认交换目录在数据库同级external/下，通常为data/external/，内含未发布正文和完整提示词，不要上传或公开。--exchange可指定其他本地目录。默认阶段摘要在此模式中使用机械汇总；剧情策划、创作、双审、修订、人物认知、跨章审核和抽取依然通过V2工作流。等待外部抽取不是抽取失败。

外部代跑可在writing.external_models按任务指定供客户端选择模型的标签，例如：

```json
{"default":"writer","review_editor":"reviewer-A","review_reader":"reviewer-B"}
```

这只是请求元数据，外部客户端必须实际调用相应模型；NovelKit无法验证外部模型身份，不会直接操控其他客户端。

真实OpenAI兼容API可在llm.task_models中按任务覆盖模型名称，例如：

```json
{"creative_plan":"YOUR_PLANNER","write":"YOUR_WRITER","review_editor":"YOUR_REVIEWER","review_reader":"YOUR_REVIEWER","extract":"YOUR_EXTRACTOR"}
```

请用服务商实际支持的模型ID替换占位符。未指定任务仍使用既有model/extract_model回退规则。各模型仍通过同一个已配置的OpenAI兼容服务地址访问；不提供跨服务商自动路由。任务路由变化会使旧创作检查点失效。

API调用默认写入本地data/model_usage.jsonl（实际位置为配置数据库同级；可通过llm.usage_log设为false关闭，或设为文件路径）。记录模型、任务、耗时、结果状态与服务商实际返回的Token字段；不保存请求正文、API Key、响应正文或异常细节。流式用量需服务商支持，可开启llm.stream_usage请求返回usage，遇不兼容的400/422响应会移除该选项重试。缺失用量不伪造、不估算，不等于实际消耗为零。统计命令：

```bash
python -m novelkit.model_usage
```

本阶段新增11项离线测试；累计120项通过。包含真实V2流程与外部文件交换桥接的集成测试，以及模拟HTTP响应的任务路由、流式/非流式用量统计测试。没有请求真实付费API，也未验证Codex/WorkBuddy实际端到端代跑。暂未实现预算硬限制、真实费用换算、经验应用效果统计或真实小说盲测。

## 第六批：读者期待台账、经验观察及重复失败反思

OpenAI兼容API及新版外部AI代跑默认启用，其他适配器可显式配置writing：

    "expectation_ledger_v2": true,
    "expectation_context_chars": 2400,
    "failure_reflection_v2": true

跨章评审在已有阶段总结与读者期待之外，增加结构化期待更新：open（建立）、progressed（推进）、fulfilled（兑现）、可选建议兑现章号、来源章节及逐字正文证据。只能使用已提供的期待编号更新旧承诺；不得把计划中的兑现标成已兑现。审核报告同时绑定章节版本与此前台账版本；只有通过且与正式正文匹配的阶段报告参与台账重建。历史修改后失效的依赖记录需要重审，不会自动继续沿用。先前的非结构化报告不自动回填。台账中临近建议兑现时间的未兑现期待优先进入后续章节策划和正文上下文；到期标记是提醒，不是新的硬性阻断条件。每次阶段审核最多8项更新，最多提供40项活跃期待，章节上下文默认最多12项且受字符预算限制。证据逐字匹配不能证明模型对剧情的语义判断正确。

经验观察直接基于creative_v2日志中的案例引用编号、初审和复审阻断类别及与当前正文哈希一致的已接受版本。查看报告：

```bash
python -m novelkit.learning --project YOUR_SLUG report
```

可评价报告中某案例的current_run_ids：

```bash
python -m novelkit.learning --project YOUR_SLUG rate CASE_ID RUN_ID helpful "人工阅读后的具体理由"
```

helpful也可替换为neutral或harmful；同一案例与运行取最新人工评价，过期正文不计入当前反馈。统计是案例进入提示词的记录及观察相关性，不证明模型实际采用了案例或案例具有因果效果；不会自动批准、退役或调整检索权重。此前已存在的创作日志可直接用于统计。

同一章节的修复循环中再次出现相同阻断类别时，系统记录先前证据、建议和当前失败情况（repeat_diagnosis），把这些信息交给后续修复；此前局部修复无效时可升级为章节重构，结构性问题依旧进入重新策划路径。仍受原修复次数限制，不承诺自动解决所有问题。重复类别只是启发式诊断，不等于已确认根因。

新增8项离线测试，累计128项通过；包含结构化期待状态及版本失效、正文实际上下文集成、经验报告和人工反馈，以及重复失败修复升级。没有进行真实模型创作或对照实验。

## 第七批：独立人物行动候选、场景级创作及语义文风诊断

本阶段的三个能力会增加模型请求和上下文消耗，暂时默认关闭；API模式及新版外部AI代跑均可通过本地config.json的writing对象单独启用（保留已有配置）：

```json
{
  "character_decision_v2": true,
  "scene_write_v2": true,
  "style_drift_v2": true
}
```

人物推演为本章策划中最多4个不同人物分别调用character_decision，仅传入人物自己的已记录认知、姓名和拟定目标，不直接传入其他人物认知、客观事件或完整剧情。输出2至3项行动候选、代价、理由、引用的认知编号、选择和不确定性；引用编号必须存在。拟定目标不是已发生事实，认知记录可能不完整，模型也可能推断出错误信息，因此这不是可证明的认知隔离或完整多智能体模拟。独立决策作为写作者构思参考，不自动改变正式世界状态。

场景模式按剧情策划中的1至5个场景逐个调用scene_write，提供当前场景、已完成的本章正文、下一个场景及目标篇幅，避免场景之间重复或提前写出后续情节。初次创作期间每次完成的人物决策及场景正文保存至现有检查点；正常服务中断后复用已完成部分。重新策划阶段重新生成整章，暂未保存该轮的逐场景子检查点。场景正文拼接后必须执行原有整章双审、硬红线及适用的跨章验收。对具有唯一引文、范围明确的单场景表达问题调用scene_repair，保留其他场景原文；跨场景、结构性、全章评分及重复失败仍采用原有局部修订、章节重写或重新策划路径。修订后重新进行整章审核。场景边界不是永久的正文元数据；全章或精确局部修订后不再使用失去对应关系的旧边界。

文风诊断仅在有已批准且检索进入当前上下文的作者档案时调用style_drift，与最近至多3章的首尾节选及当前正文进行语义比较。输出consistent/drift/uncertain，检查当前正文、参考资料的版本标识及逐字引文；无档案记为skipped，调用或格式异常记为unavailable。报告保存在creative_v2的assessed日志中，不自动新增阻断条件或将不同叙事场景视为文风退化。需要进一步实测才能决定是否将某些偏移纳入正式质量门禁。

新增任务名character_decision、scene_write、scene_repair、style_drift可用于原有llm.task_models及writing.external_models路由。初次创作子检查点依赖checkpoint_v2；外部桥接依然通过文件交换推进。开启新增模式前建议先备份数据库，在小样本上观察质量与用量。

新增7项离线测试，累计135项通过；模型替身验证实际流水线、人物输入隔离、场景中断恢复、场景修复和整章复审、文风报告版本与证据，以及诊断不绕过原有门禁。尚无真实模型对照、完整冲突仲裁或文学质量提升证据。

## 第八批：历史认知回填、API预算和人工盲评

历史作品可以使用新版结构化人物认知，无须重写历史正文。默认仅检查，不修改数据库，也不调用模型：

```bash
python -m novelkit.backfill --project YOUR_SLUG --from 1 --to 20
python -m novelkit.backfill --project YOUR_SLUG --from 1 --to 20 --apply
```

每批最多连续20章，建议从最早章节按顺序执行。--apply需要已配置真实API，禁止使用离线演示模型。状态为current、needs_backfill、missing_body；有效记录不重复抽取，缺章或抽取失败即停止，已完成记录保留。回填只追加认知日志，不重写正文、标题、大纲或原有抽取资料。新记录绑定前文正文版本以及实际引用的历史事件描述与因果；同一事件编号对应的内容重新抽取发生变化时，依赖记录不再生效。历史正文变化会保守地使后续新记录失效。旧格式记录仍兼容读取，建议回填升级其版本绑定。回填期间发现引用版本或当前正文发生变化则拒绝保存。该命令尚未接入外部AI文件交换模式，也不提供全书自动重审；历史回填真实性需人工抽查。

真实API配置llm新增以下可选预算（0表示不限）：

```json
{"max_api_attempts": 30, "max_reported_tokens": 100000, "stream_usage": true}
```

请求次数包括失败与自动重试，在发起下一次请求前严格限制。Token阈值依据服务商已返回的total_tokens（或输入、输出之和），达到阈值或出现未知用量后停止继续调用；单次请求可能超过剩余阈值，因此不是精确的硬Token上限。流式服务商须支持返回usage，否则预算模式会暂停。预算按当前OpenAICompat实例累计，重新启动命令会重新计数，不能代替服务商账户级/月度额度。预算暂停时保留创作检查点；如果正文已保存而记忆尚未抽取，不将预算暂停写为抽取失败旗标，之后恢复原流程。批量创作出现质量或预算阻断、键盘中断时返回非零退出码，不再误报成功。外部客户端的实际Token与费用仍无法测量或限制。

新增人工配对盲评工具。先在两个独立测试数据库中使用相同初始设定、前文、模型、预算分别运行V1（creative_v2=false）和V2，并记录实际配置。不要拿正在连载的数据库直接实验。工具仅比较已经存在的连续正文，不生成小说：

```bash
python -m novelkit.benchmark prepare --v1 data/v1.db --v2 data/v2.db --project YOUR_SLUG --from 1 --to 3 --out data/bench-3
python -m novelkit.benchmark score --out data/bench-3 data/reader1.json data/reader2.json
```

prepare检查两份数据库独立、基础作品设定一致、连续章节完整，将版本随机对应到blind/A.md、B.md并提供rating.json。只向评审提供blind目录，不提供private_key.json。每位评审使用独立编号填写A/B各六项1至10分：plot剧情、character人物、prose文字表达、pacing节奏、continuity连贯性、read_on追读意愿；preference为A/B/tie。score检查实验ID、重复评审和正文哈希，统计各维度均分、V2-V1分差及偏好票数。作者名或正文内容本身可能暴露版本，因此不是强匿名；工具不验证模型、预算及完整初始状态等实验条件是否真的相同，须由实验组织者记录并控制。建议先3章，再20章、50章，并记录完成率、Token、耗时、人工修订量。不能把测试替身的分数当真实质量结论。

根目录AGENTS.md提供外部AI执行约束，与V2文件桥接配合；旧客户端本地Skills如仍指向旧流程，需同步更新。该规范不等于自动安装插件或自动调用不同模型。

新增13项离线测试，累计148项通过。实际模型API、用户历史正文回填及人工盲评尚未运行。尚未完成历史多章安全重构、跨服务商路由及实际质量验收。

## 第九批：历史多章节隔离修订候选

历史多章节修订先生成独立候选包，再对其前后文复审。两条命令均以只读模式打开正式数据库，需要真实API；不写回正式正文、派生记忆、版本历史或大纲。

```bash
python -m novelkit.revision_batch --project YOUR_SLUG propose --from 12 --to 14 --reason "修正道具去向及后续人物行为" --out data/repair-12-14.json
python -m novelkit.revision_batch --project YOUR_SLUG review data/repair-12-14.json --lookahead 10 --out data/repair-12-14-review.json
```

每次最多选择连续5章。模型提出对应章节唯一原文定位的替换内容，拒绝重复、越界、重叠或缺失原文的修改。仅将候选正文写入指定新文件，不覆盖已有输出。候选包绑定作品基础设定和全部已写章节的正文、标题及大纲；后续任一已写章节发生改变时，旧包不得继续使用。

复审覆盖前一章、目标范围及随后1至20章（默认5章），每组最多5章、相邻组重叠1章，检查修改对人物认知、因果、伏笔和未修改后文的影响。问题必须有对应正文的逐字证据。报告记录候选包哈希、审查范围、未审查后续章数和阻断状态。scope_passed仅意味着限定范围没有模型报告的high问题，不代表全书一致或文学质量达标；canonical_write_allowed始终为false。历史记忆缺少完整字段来源，现阶段不自动把候选稿合并到正式数据库，也不宣称已完成全量派生记忆重建。

另修复作品清理遗漏craft_case、creative_checkpoint两张新版表的问题，沿用原有显式清理入口，不新增自动删除机制。

第九批新增7项测试通过；原上传V1副本加这些测试共71项通过。由于当前环境无法直接克隆仓库，未重新执行完整最新V2回归套件。新文件与本地测试版Git Blob一致；真实历史修订、外部客户端代跑及跨服务商路由尚未验证。

## 第十批：隔离式历史派生记忆重建

旧库中人物静态档案、世界设定和关系部分字段缺少逐章来源，不能通过局部删除准确恢复。因此新增独立重建工作区，源库始终只读。必须提供作者确认的开书设定，不从污染的旧记忆猜测初始状态。仅保留原作品基础信息、卷计划、章节标题/大纲/正文；从开书设定重新构造人物、关系、世界观、事件和伏笔。开书设定中的book和volumes不用于覆盖源库；events必须属于第0章，foreshadows只能是尚未推进或兑现的初始条目（planted_chapter=0）。如原圣经包含未来伏笔或已发生事件，应由作者单独整理确认后再提供。

```bash
python -m novelkit.rebuild_workspace prepare --source data/novel.db --project YOUR_SLUG --bible data/approved-initial-bible.json --out data/rebuild-test
python -m novelkit.rebuild_workspace advance --out data/rebuild-test --limit 20
```

prepare不调用模型，输出目录必须不存在。也可在prepare中传入 --packet data/repair-12-14.json --review data/repair-12-14-review.json，使用第九批限定范围通过、哈希匹配的候选正文；报告通过不代表全书已经通过质量审核。

advance需要真实API，每次最多20章，从第1章开始依次重建。每章抽取与正文入库在候选数据库事务内完成，失败不写入该章；再次执行相同命令会跳过已完成章节。重建期间未来正文未写入候选数据库；不使用旧抽取缓存。保留原章节标题，机械重建阶段摘要以减少模型调用。输入清单哈希、源作品版本及候选正文抽取状态不匹配则停止。源码更新、作者手工修改派生记忆等不在当前版本校验范围内，禁止把此工作区当作正式续写库。报告中的high_flags需要人工排查。

输出candidate.db和input.json只用于隔离验证，不是完整的生产库替代品。旧版本历史、批注、人工维护的额外档案、创作案例库、V2结构化认知和读者期待未复制；需另行迁移/回填、重新审稿和核对后才能考虑正式合并。canonical_write_allowed始终为false。input.json包含全部正文，仅放在本地已忽略的data/目录内。尚未开放自动替换源库。

本轮新增7项测试实际通过；原上传V1副本加新测试共71项通过。未重新执行最新V2完整回归。真实历史作品重建及模型语义准确性尚未验证。

## 第十一批：创作案例检索优化与显式多服务商路由

创作案例检索先按作品、已批准状态及章节范围筛选，再按关键词和标签排序；仅对可能入选的案例读取来源正文验证版本，同一来源章每次检索最多读取一次。保留旧数据库和原有案例数据，不需迁移。序列化案例列表严格计入 JSON 括号及分隔符预算（不含固定提示文字），超出预算的案例可跳过并尝试后续候选。此预算为字符数而非 Token 数。合成1000章、1000条无关历史案例测试中，相关的全局案例被正常选中且未读取无关来源正文；尚未完成千章全流程性能测试或语义检索准确率验证。

真实 API 模式下可在本地 config.json 的 llm 对象中增加 providers 与 task_providers，例如（地址及模型名称是占位符，请换成实际服务商提供的配置）：

```json
{
  "providers": {
    "review": {
      "base_url": "https://review.example/v1",
      "model": "YOUR_REVIEW_MODEL",
      "api_key_env": "NOVEL_REVIEW_KEY",
      "max_tokens": 3000,
      "timeout": 120,
      "json_mode": true,
      "stream_usage": false
    }
  },
  "task_providers": {
    "review_editor": "review",
    "review_reader": "review"
  }
}
```

在当前终端设置相应环境变量 NOVEL_REVIEW_KEY；不要将实际密钥写入 providers 或提交仓库。附加服务商必须为 OpenAI 兼容接口，使用 HTTPS（仅本机 HTTP 可无密钥），禁止 URL 中携带凭据、查询参数或片段。未配置路由的任务继续使用原默认服务商及 task_models；已路由任务以该附加服务商的 model 为准，优先于 task_models，不会在失败后自动跨服务商回退。所有任务仍共用单次运行的 API 请求次数及已报告 Token 预算，日志以服务商别名:模型区分附加服务商用量。附加服务商非密钥配置纳入检查点签名，变更后旧检查点不再复用。默认服务商的配置及密钥要求不变；不配置 providers/task_providers 即保持原行为。外部 AI 文件交换不受影响。

请仅配置可信服务端点，小说正文及上下文会发送到相应服务商。未实测真实服务商、费用、跨模型审稿质量或并发。新增12项离线测试（检索5、配置3、模拟HTTP4）在本地通过，两个此前远程162项测试环境均已确认通过；本轮完整远程测试以GitHub Actions实际结果为准。

## 第十二批：创作投入分级、人物冲突仲裁与补充上下文分配

新增 writing.creative_effort，默认 manual，沿用原有 scene_write_v2、character_decision_v2、style_drift_v2 等开关，不自动增加模型调用。可选 standard、deep、adaptive：

- standard：剧情候选、整章正文、独立双审、原硬红线、原有适用的跨章审查及记忆更新；不启用额外的独立人物决策、场景分写或文风诊断。
- deep：额外启用独立人物行动、行动冲突仲裁、分场景创作和文风诊断（没有已批准作者档案时跳过文风诊断）。
- adaptive：开篇前三章、阶段审查边界、计划兑现伏笔、显式标注 importance=high/climax/关键/高潮/4/5，或大纲中至少4个角色的章节采用deep，其余采用standard。此为确定性启发式，不保证准确识别所有重要剧情。若常规章的结构性问题触发已有重新策划路径，该次重新生成升级为deep，仍遵守原修复次数限制。

独立人物决策后，有至少两个不同人物时可追加character_arbitration任务。作者层协调各人物选择产生的碰撞、代价、后果与不确定性，校验报告的输入版本、人物集合及选项编号；不得直接更改人物已选行动。输出作为写作参考，并非已经发生的事件；无法仅凭编号校验保证语义上不存在越权认知。首次生成期间仲裁结果保存至场景子检查点，中断后复用。manual模式可单独配置character_arbitration_v2=true（自动启用其所需的人物决策）。旧版场景子检查点可能因新增仲裁维度重新生成。

可在本地config.json的writing对象中设置（保留其他字段）：

```json
{
  "creative_effort": "adaptive",
  "supplement_context_chars": 6000,
  "craft_context_chars": 2400,
  "story_context_chars": 3000,
  "expectation_context_chars": 2400
}
```

supplement_context_chars仅控制三个附加记忆模块的分配额度：案例、结构化认知、读者期待。按模式设定权重，并在各自上限内重新分配剩余额度。未指定时，manual沿用各项原预算，standard默认4500字符分配上限，deep默认各项上限之和。固定提示文字、主上下文、正文、审稿内容以及场景前文不计入该额度；这不是完整提示词或Token硬上限。禁用某模块时暂不将其额度动态回收。执行策略和分配额度记录在planned日志中，并通过现有上下文签名参与检查点匹配。分级不改变原有审稿阈值、静态硬红线和跨章门禁配置。

新增8项离线测试：模式选择、额度分配、无效配置、仲裁完整性与版本校验、普通章双审、关键章仲裁和场景中断恢复。上轮174项完整测试已在Windows及Linux的GitHub Actions中通过；本轮测试结果以实际CI日志为准。尚未进行真实API、实际Token节省量或创作质量对照实验。

## 第十三批：千章级认知版本元数据压缩与可同步 Skill

新生成的story_state_v2记录用固定64字符的prior_digest替代逐章增长的prior_versions。链式摘要按章号递增组合前一摘要、章号、实际正文哈希；读取时逐章计算前缀，仍检测任何前文正文修改、插入或删除。旧prior_versions及更早格式的日志保持原读取兼容，旧日志不会被自动重写。回填状态检查同时识别新旧绑定格式。无历史事件引用时跳过额外一次全量事件重放。新格式只使前文版本绑定字段从每章线性增长变为固定大小；历史全文读取、旧日志解析、事件依赖及其他日志仍有开销，不代表整个数据库或完整创作流程达到线性时间复杂度。未经真实千章创作不能宣称全流程性能达标。

新增可版本控制的skills/novel-studio/SKILL.md。保留原.gitignore中的客户端目录忽略规则，不直接覆盖本地已有技能。从仓库根目录执行：

```bash
python -m novelkit.install_skill --client codex
python -m novelkit.install_skill --client codex --apply
python -m novelkit.install_skill --client workbuddy
python -m novelkit.install_skill --client workbuddy --apply
```

默认只检查；Codex目标为.agents/skills/novel-studio/SKILL.md，WorkBuddy目标为.workbuddy/skills/novel-studio/SKILL.md（沿用原项目布局）。已存在不同内容时报告conflict，不覆盖；核对旧技能后可显式使用--apply --replace，保留SKILL.md.pre-v2.bak且不覆盖已有备份。技能要求沿用真实V2流水线、连续处理外部模型请求、独立审稿、诚实报告阻断，避免旧版prompt/ingest/apply绕过门禁。安装后仍需在实际客户端确认技能加载和执行，安装测试不等于客户端端到端兼容性测试。

新增6项离线测试，覆盖新旧版本记录、前文修改、千章合成数据版本元数据及重放、技能安装与旧版本保护。上轮182项Windows/Linux测试已确认通过；本轮结果以GitHub Actions实际日志为准。没有调用真实模型或修改正式小说数据库。

## 第十四批：真实创作试验驱动的篇幅门禁与题材提示词修复

V2 新增 writing.creative_min_words（0至50000的整数，默认0保留原行为）。例如设为3000时，本章正文低于3000字即使静态评分或双审通过也不能正式入库；按现有有限修复与重新双审流程处理。该配置进入已有工作流签名，变更会使旧检查点失效。启用时写作提示明确最低字数，不再与目标字数的浮动范围产生冲突。此门禁仅适用于V2正式创作，不会追溯拦截已保存旧章或直接导入正文。

通用作者提示不再默认注入迪化喜剧、现代梗、仙侠固定单位及等阶规则；依本书设定、文风及人物来历决定。章节结尾可以用具体结果、新问题或悬念，不再强制截断对白。读者审核更关注剧情兑现、真实收益、损失及关系变化，而非一律强行打脸或反转。语义审稿仍受模型判断限制；这些变化没有证明普适文学质量提升，也没有增加中等级问题数量硬门禁。

新增4项离线测试，在不加载实验项目配置的干净源代码副本中累计192项通过。真实创作实验的正文、数据库和交换文件仅保存在本地，不提交到仓库。

## 第十五批：已入库章节审稿反馈的跨章传递

真实创作试验发现：单章通过门禁后，仍可能存在中等级节奏、重复、爽感等意见；这些意见此前主要存于审稿日志，下一章没有可靠的专用反馈入口。新增可选配置 writing.review_feedback_v2（默认false，保留既有工作流）和 writing.review_feedback_chars（默认1400，0至6000整数）。

启用后从最近三章的实际已接受版本检索mid/low意见，匹配run_id、attempt、当前正文哈希和对应assessed报告，排除未接受、已改稿、仍存在阻断或引文无效的报告。按严重度及章节新近程度排序，去除同章同类别同引文重复项，最多6项且序列化JSON列表不超过字符预算；固定说明不计入预算。依赖Python 3.11所用SQLite JSON函数。只将匹配到的意见用于当前章的策划、写作及修订提示，并在planned日志中记录来源版本；不自动改写历史正文，不把审稿意见当成故事事实，不将mid/low数量机械升级为阻断，不宣称已经自动解决问题。额外反馈预算独立于原三个补充记忆模块。

本轮新增4项专项测试，干净源码副本累计196项离线测试通过。实际文学质量与跨章反馈效果仍需连续创作观察，不属于工程测试结论。

## 第十六批：跨章反馈效果与语义剧情重复诊断

新增可选配置 writing.progress_review_v2（默认false）。开启后，在本章双审、静态硬门禁和适用的阶段审查通过之后、记忆抽取和正式保存之前，追加一次 progress_review 模型任务。比较最近三章真实正文，逐项检查已传入的审稿反馈是否有改善证据。输出addressed、partly_addressed、persists、not_applicable、uncertain五类状态；历史反馈必须仍匹配对应来源正文版本和引文。逐章比较冲突发起机制、关键破局方法和实际后果三个维度，按模型判断生成distinct、partial、repeated或uncertain。相同场景、器物或连续伏笔不自动等同于重复；报告必须包含新旧正文中的有效引文，输入及输出绑定版本和完整请求摘要。重复反馈与部分改善属于诊断，不自动新增硬门禁，也不证明反馈具有因果效果。

配置示例（合并到原writing对象）：

```json
{"review_feedback_v2": true, "progress_review_v2": true}
```

报告写入creative_v2的progress_review阶段，并保存于检查点，正常恢复时无需重新请求已完成诊断。模型返回结构或证据无效时明确记为unavailable；服务中断、预算暂停或外部等待按原工作流恢复。该功能额外读取最近三章正文并调用一次模型，尚无实际Token节省证据。可通过原有task_models/task_providers配置progress_review路由。当前只诊断并保存结果，不根据诊断自动关闭、调权或永久清除历史意见。

新增5项测试，干净源代码副本累计201项全部通过。使用实际实验小说第4、5章已接受正文及对应创作日志进行两次独立诊断请求，结果均通过程序版本与证据校验；由同一ChatGPT分角色完成，不等于人工或不同模型盲评。实验小说正文、数据库与请求响应不提交GitHub。

## 第十七批：创意竞争与关键场景成对试写

新增可选 writing.creative_competition_v2（默认false），以及 writing.creative_trial_v2（启用竞争时默认true）。正常写作/外部代跑工作流均可使用，不改变已有双审、静态硬门禁、阶段审查、记忆抽取或正式入库规则。

```json
{"creative_competition_v2": true, "creative_trial_v2": true}
```

流程：creative_diverge提出三个剧情方向（发难、破局、代价、核心卖点、阅读价值及后续潜力）；creative_select重新标记匿名候选并比较，拒绝选中不可行候选；creative_expand仅扩展胜出候选，生成原有合法策划结构、2至4个阅读情绪意图与关键场景的两种表达方式。启用试写时，两个creative_trial请求分别生成真实正文片段（提示300至500字，程序容许200至650字），creative_trial_select比较两段文字并要求两者逐字证据，tie保留为评审结论、确定性选择A供后续生成。匿名标签按内容摘要排序，避免固定原提案顺序，不代表不同模型独立盲评。正文模型收到胜出创意和试写参考，不收到其他候选全文。选优依据仍为模型判断，字段不同不能证明语义真的不同；扩展和最终正文仍须原有审核。首次竞争各阶段写入competing检查点，版本不一致不复用；结构性重构时也重新竞争，但本轮重构内尚未增加逐步骤API检查点。日志记录competition及competition_replan，便于后续人工审美校准。新增的情绪意图仅参与创作指引，尚未实现实际情绪效果的专用评价，也未自动训练模型或更新作者偏好。

与原一次creative_plan相比，启用场景试写后首次策划用6个模型任务（增加5个）；关闭场景试写时3个。建议只在重点章节显式启用，任务路由沿用已有配置；真实Token与费用须另行测量。

新增5项离线测试，本地206项全通过。实验第6章基线与竞争版来自同一前五章数据库、同一适配大纲及相同普通创作模式，实际运行至完整候选正文和双审；由同一ChatGPT分角色回应，尚无人工或独立模型盲评。实验正文、数据库、交换数据不上传GitHub。

## 第十八批：证据分级的小说研读入口

新增 novelkit.literary_study：prepare将本地研读笔记或有权使用的正文片段（40至12000字符）绑定原著、作者、来源、定位、资料类型、使用声明及完整摘要。study发出literary_study任务，输出1至4条暂定经验、适用条件、反例、原创验证方法和材料内逐字证据。支持--exchange外部模型桥接（exit75），或现有API配置。公开简介、评论、访谈均以自己的归纳笔记输入，不能作为小说原文，程序限制其只能提出作品级假设；正文片段也只能支持局部研究。摘要绑定的是本地笔记，不证明网页真实性或访问权限，来源核验仍由研究者承担。不自动抓取网站、不绕过付费墙、不默认复制全文。

queue把经过版本及结构校验的报告写入现有craft_case待批准队列；保留来源摘要与适用条件，避免把原文引文送进后续写作。报告和来源文件应在私有data目录长期保留；仅保存摘要不会自动恢复资料。人工批准仍使用craft_memory approve，未经批准不会检索。当前不自动校准作者审美、不自动评价经验有效性、不实现全文分章或自动联网抓取。

示例：python -m novelkit.literary_study prepare --work 作品 --author 作者 --kind criticism_note --origin https://example.org/article --locator 评论 --rights original_research_note --file data/note.txt --out data/source.json
然后 python -m novelkit.literary_study study data/source.json --out data/study.json --exchange data/study-exchange
最后 python -m novelkit.literary_study queue data/source.json data/study.json --project YOUR_SLUG

## 第十九批：真实候选稿成对偏好学习与审美记忆

新增 novelkit.preference_learning 和 novelkit.aesthetic_memory。prepare接收同一目标的两份实际候选正文及共同上下文，每篇100至24000字符；按内容摘要规范化顺序，绑定pair_id。learn运行两次preference_compare，互换A/B展示顺序，要求双方逐字证据、理由和A/B/tie/uncertain选择。仅在两次均偏好同一实际文本时，调用preference_distill，提炼一条含适用条件、例外、验证方式和双边证据的候选经验；否则记录inconclusive，不生成经验。比较材料、报告、模型声明、正文版本和选择均可追溯；模型标签由操作者声明，不等于身份认证。两次同模型判断不是两名独立评审，顺序一致也不证明偏好正确或手法具有因果效果。

示例：
python -m novelkit.preference_learning prepare --kind scene --context data/context.txt --first data/first.txt --second data/second.txt --out data/pair.json

python -m novelkit.preference_learning learn data/pair.json --evaluator YOUR_ACTUAL_MODEL --exchange data/preference-exchange --out data/preference-report.json

python -m novelkit.preference_learning queue data/pair.json data/preference-report.json --project YOUR_SLUG

python -m novelkit.preference_learning list --project YOUR_SLUG

支持API或--exchange外部模型桥接（exit75）。外部模式通过确定性请求响应复用已完成比较；API模式目前没有额外子步骤检查点。queue重新校验完整报告，将比较结果及原文证据写入项目run_log的aesthetic_preference_v2记录，有一致偏好时加入现有craft_case待批准队列；同pair_id的同一报告幂等，禁止覆盖不同报告冒充更多支持；改变共同上下文会产生不同pair_id，仍不能将它当作独立样本。原始pair/report及交换记录应保存在私有data目录。进入创作上下文的经验不包含双边原文引文，且需要现有craft_memory approve显式批准。当前不自动提升权重、不自动批准、不跨项目传播、不训练模型；真实独立模型多评委校准、经验效果验证与淘汰、自动抽取流水线候选及按需触发尚待开发。

新增6项专项测试，本地218项完整回归通过。真实实验用第六章两份候选正文及两段试写，共四次顺序交换比较和两次经验提取；同一ChatGPT两次均偏好同一文本，产生两条暂定经验。与此前十条文学研读经验共同保存在独立实验库中，均pending，未影响正式写作。实验内容不上传GitHub。

## 第二十批：阅读体验、情绪意图兑现及卖点追踪（基础版）

writing.reader_experience_v2 默认false。启用时通过原有双审和阶段门禁后、入库前追加 reader_experience 和 reader_intent_match 两个模型任务。第一轮仅提供作品定位、最近两章及当前正文，不提供策划、审稿结论或显式卖点台账；第二轮对照reader_beats（普通策划使用reader_expectation）和作者显式声明的卖点。八维诊断采用strong/mixed/weak/not_applicable/uncertain，不新增硬门槛。逐字证据和请求摘要验证的是报告来源，不证明真实读者情绪或语义判断正确。同模型分角色不属于独立评价。报告无效记为unavailable；服务中断沿用原恢复路径，第一次读稿完成后保存检查点。最近两章正文会增加上下文开销。

writing.selling_points_v2 是项目slug到列表的映射，例如 {"my-book":[{"id":"ability","promise":"利用遗声发现机会","limits":"不能读取未来"}]}。启用阅读体验后按作者声明追踪demonstrated/suggested/repeated/absent/uncertain；候选用途不修改人物或世界观。只读取最近十章已接受且当前正文、最近前文版本与卖点配置均匹配的报告，按独立字符预算selling_point_context_chars（默认1800）传回策划与正文。历史数据尚未自动回填；没有记录不代表没有展示。非阻断性诊断；不自动批准审美经验或验证学习因果效果。

新增6项专项测试。远程回归及真实正文实验结果另行记录。

## 第二十批补充：长篇TXT研读入口与可复现分层抽样

新增 novelkit.corpus_study。仅本地读入有权分析的TXT，严格解码UTF-8/GB18030（也可显式指定编码），以原文件SHA-256、规范化换行后的字符偏移、行号、段号和段落正文摘要建立索引。识别数字章号及有限全角/带圈数字，保留原始标题和物理顺序。重复章号、相同正文、跳号、倒序、无标题、缩进标题、短正文和越界均标记；疑似误切还标记上一段。不猜补正文、不自动改号、合并或删除章节。统计包含作者附言等非正文，未实现所有格式的自动清洗；相同正文仅检测精确一致，不证明其余正文无缺失或近重复。

示例：
python -m novelkit.corpus_study index data/book.txt --work 书名 --author 作者 --expected-end 1952 --out data/index.json

python -m novelkit.corpus_study sample data/index.json --opening 3 --strata 4 --budget 31000 --out data/plan.json

python -m novelkit.corpus_study packets data/book.txt data/index.json data/plan.json --rights authorized_for_analysis --out data/packets

再用已有 literary_study study / queue 接口研读各包。抽样选用未标记异常且在长度上限内的完整候选段，优先开篇，按物理文件顺序等分区间选中心附近样本，严格遵守字符预算；这些区间不是剧情阶段。超长、异常段或预算不足的候选不会强制截断或补齐。发包重新计算并核对索引、文件版本和抽样计划；保留每包来源定位。当前只提供抽样入口，不声称全文语义研读，不自动抽取长篇伏笔，不自动批准经验。实际实验用用户提供的私人TXT执行全文件索引、6个章节段研读；所有新增经验pending。原著、索引、研读材料、响应、数据库均不提交公开仓库。新增4项专项测试，本地228项回归通过。

## 第二十一批前置：全文连续研读与真实覆盖率

新增 novelkit.deep_study。以原始文件SHA-256、严格解码、归一化换行及字符偏移建立完整无重叠、无缺口的物理单元计划。中文/阿拉伯数字标题仅用于优先切分，不代表章号核验或剧情阶段。默认每单元最多10000字符（可配置1000至12000），包含序章、附言、异常编号等，既不丢弃也不自动修补原文。每本独立SQLite进度库，完成报告绑定原文、前一份报告摘要、任务提示词、逐字证据；按连续前缀校验后续跑。重复执行不重复累计已验证单元；损坏进度、原文变化、无效报告均阻断。记录evaluator为操作者声明，不认证模型身份；输入字符数为通过报告的请求字符数，不是Token或真实账单。每次run受新单元数和输入字符预算控制，外部桥接exit75时需提供真实模型响应。支持已有API适配器；默认Mock禁止用于正式研读。

```
python -m novelkit.deep_study prepare data/book.txt --work 书名 --author 作者 --rights authorized_for_analysis --out data/full-plan.json
python -m novelkit.deep_study run data/book.txt data/full-plan.json --db data/study.db --evaluator ACTUAL_MODEL --max-units 20 --max-input-chars 250000
python -m novelkit.deep_study status data/book.txt data/full-plan.json --db data/study.db
```

run可增加 --exchange data/study-exchange 使用真实外部响应，每次续跑保持原文、计划、数据库及evaluator不变。逐单元提交，API失败或进程停止不覆盖已完成记录。每轮验证已保存前缀，存在本地CPU开销；字符预算仅限制单次run拟执行的请求，不包含失败重试、供应商计费、输出或其他任务。API模式使用已有配置，请在本地设置API预算；不会从仓库获取密钥。报告中的前文摘要和开放问题只是连续性提示，目前不是完整跨章因果图或永久伏笔台账。覆盖率按归一化文件字符计算，包含非正文及异常段，不代表原著版本完整、章号准确或每个细节已充分理解。未通过研读不能计入覆盖；先前抽样不计入连续进度。计划及原文、数据库、交换记录均属私有数据，不提交公开仓库。

本次实际为13部TXT生成连续计划，另1部严格解码失败未替换乱码；《逆天邪神》实际连续研读6个单元（序章至第12章，45915/7638655字符），由当前ChatGPT处理外部请求；其余仅建计划。报告观察尚未批准或进入创作。新增5项专项测试，本地233项回归通过。剧情阶段归纳、跨单元长期伏笔检索、经验验证及自动淘汰仍待开发。

## 第二十一批前置补充：长期研读记忆与跨单元归纳

新增 novelkit.study_memory，deep_study run 增加可选 --memory-v2。对已经通过逐字证据、正文版本和报告前缀校验的历史观察与疑问建立本地二/三字词法倒排索引，默认最多返回5项、2400字符、每历史单元最多2项。自动召回仅查询上一单元之前的已研读历史；紧邻单元仍由原 previous 提供。召回结果记录来源单元和报告摘要，非正文观察不入索引，疑问仍是可能过时的假设。当前单元报告证据仍须来自当前原文。不是向量语义检索，不能保证召回所有线索；不自动判定伏笔关闭。旧报告和旧请求保持原格式，启用新模式后按单元记录lexical-v1，与研读报告同一事务提交；恢复时确定性重建并验证，不需要重做既有模型研读。历史算法升级必须保留旧版本回放能力。前缀重建及检索存在本地计算开销，尚未做千单元级性能验证。

```
python -m novelkit.deep_study run data/book.txt data/full-plan.json --db data/study.db --evaluator ACTUAL_MODEL --memory-v2 --max-units 20
python -m novelkit.study_memory search data/book.txt data/full-plan.json --db data/study.db --query 关键线索
python -m novelkit.study_memory synthesize data/book.txt data/full-plan.json --db data/study.db --start 1 --end 9 --evaluator ACTUAL_MODEL
```

synthesize支持 --exchange data/study-exchange，2至12个已研读连续单元窗口，基于已验证报告而非重新输入整段原著，输出候选阶段边界open/closed/uncertain、摘要及跨单元关联。每条关联必须引用至少两个不同单元的观察编号，限定在当前窗口和非附言观察；保留适用条件、局限和开放问题。归纳依据绑定报告版本，相同输入幂等复用；不强制判定窗口为完整剧情阶段，不等同全书长线因果图，不自动转为创作规则。当前不自动切分剧情阶段、追踪伏笔生命周期、验证经验有效性或跨书泛化。

本次在原有6个实际研读单元基础上续跑3个（第13至18章），累计68034/7638655字符、9/979单元、36项研读观察，另完成一次1至9单元的真实归纳，5项候选关联，阶段仍开放。当前ChatGPT执行真实外部请求，无独立读者验证及付费API；归纳本身不增加原文覆盖率。新增3项专项测试，本地236项完整回归通过。原著、报告、索引、实验库及交换记录保持私有。

## 第二十一批：多书研读监督器（有限会话版）

新增 novelkit.study_supervisor，私有JSON清单为数组，每项包含work、file、plan、db；路径相对清单目录或使用绝对路径，禁止重复作品、输入输出路径冲突。status验证原文版本、计划与已完成前缀，不调用模型。run按书独立运行deep_study memory-v2，最多4个worker，每本独立数据库、模型实例和预算；单书故障或等待外部响应不停止其他书。监督器之间以独立SQLite锁文件避免同时写同一书；不要同时使用旧deep_study CLI写同一数据库。完成单元逐个事务提交，重新运行从已验证前缀恢复；失败后须显式重跑，不承诺无限自动重试。模型错误只返回类型，避免泄露服务响应中的敏感内容。API模式按书分别记录供应商真实用量和缺失用量，尊重已有较低预算；Token上限为请求前检查的软预算，最后一次调用可能超出，不是金额硬限制。字符预算不含供应商内部重试及输出。外部模式没有供应商用量，保持null。每次命令是有界前台会话，不是常驻后台服务，不能跨会话自动保证总费用上限。

```
python -m novelkit.study_supervisor status private/jobs.json --workers 2
python -m novelkit.study_supervisor run private/jobs.json --book 逆天邪神 --book 凡人修仙传 --workers 2 --max-units 20 --max-input-chars 250000 --exchange private/exchange --evaluator ACTUAL_MODEL
```

真实API须显式使用 --api 替代 --exchange，并配置密钥及 --max-api-attempts 和 --max-reported-tokens（每本、每次会话预算）。不要将原著、清单、数据库、日志、响应或密钥提交仓库。当前还未实现长期累计成本硬门禁、无人值守调度、自动阶段归纳触发、语义向量检索或独立模型阅读质量评估。

本次实际用新版《凡人修仙传》严格GB18030解码生成819单元，14部计划合计9423单元、77630841归一化字符（含非正文）。两书通过真实外部模型请求完成各一个新单元：《逆天邪神》连续至第20章，10/979单元75089字符；《凡人修仙传》连续至第4章，1/819单元9232字符。当前ChatGPT执行响应，非并行付费API实测；其他12部仅验证计划。新增7项专项测试，本地243项完整回归通过。所有研读内容保持私有。

## 第二十一批补充：持续研读控制器与跨会话预算

新增 novelkit.study_campaign。在前台循环执行选定作品，每轮按书续读一批，自动进入下一轮；等待外部响应、无进展、故障或预算耗尽时停止对应任务。持续控制器按书串行轮转，原study_supervisor仍提供独立多书并行会话。支持有限的已知用量模型错误重试（默认额外一次，最多三次），不会对未知用量或被中断的请求自动重试。每批状态写stderr，最终JSON写stdout。

真实API必须显式启用--api，指定--ledger、--max-api-attempts、--max-reported-tokens，并配置真实模型密钥、地址及模型名称。累计预算SQLite绑定所选作品顺序、计划摘要、数据库路径及评价者标签，跨会话复用同一预算库和原参数。每次实际API尝试前事务性预约并提交记录，供应商返回后记录已知Token或unknown；异常退出保留pending。未知或pending用量会阻断所有后续请求；不自动重置，不提供未经供应商核对的解除方法。请求次数是本控制器同一预算库的累计尝试上限，Token为软上限（最后一请求可超出），不等于金额硬上限，不覆盖其他工具、其他预算库或此前调用。请核对服务商账单，不要用新预算库绕过未核实用量。已有模型配置的较低会话上限仍有效。持续运行目前为有界本地前台进程，需保持运行环境在线；不提供托管后台执行。现有任务路由支持按任务设置模型，自动阶段归纳及分级策略尚未接入持续循环。

```
python -m novelkit.study_campaign private/jobs.json --book 逆天邪神 --book 凡人修仙传 --evaluator ACTUAL_MODEL --api --ledger private/campaign.db --max-api-attempts 100 --max-reported-tokens 1000000 --batch 20 --rounds 100
```

无API时可使用--exchange private/exchange替代--api及三个预算参数，生成真实请求并在响应到达后重跑相同命令；外部模式无供应商Token数据。不要同时使用旧CLI写同一数据库，不要提交原著、数据库、请求、响应、清单、用量日志或密钥。

本次真实外部研读新增4单元，累计逆天邪神13/979单元（96412字符，序章至第26章）、凡人修仙传4/819单元（37135字符，第1至18章）。14部累计133547/77630841字符、17/9423单元、68项观察。未配置付费API，预算故障测试使用模拟网络响应，不宣称实际API成本或吞吐量。新增5项专项测试，本地248项完整回归通过。

## 第二十一批补充：自动阶段检查与候选伏笔生命周期

study_campaign 新增 --phase-every 4（默认0关闭，允许2至12）。同一研读库首次启用后绑定检查间隔，不允许静默改变。每次到达检查点，基于已验证的连续报告调用study_phase；检查点不是天然剧情阶段，模型可以判定open/closed/uncertain。已有阅读进度先补齐到期阶段，再读新单元；全部阶段完成后续读，不重复计入阅读覆盖。阶段报告最多更新6条候选疑问/承诺，维护open/progressed/resolved状态，保留最初证据与最新证据的观察编号。更新证据必须来自当前窗口的非附言观察，不能引用未研读内容；旧证据与最新证据可回查。每次提供最多16条未解决线索，超出轮换提供，未提供线索仍留在数据库。报告、版本与状态前缀均校验；阶段额外输入最多60000字符，与原文读取字符预算分别控制；所有真实API调用仍计入campaign累计预算。阶段语义判断是模型候选解释，不是已证实的事实，不能保证找到全部伏笔、同义线索去重或准确兑现。报告不自动进入写作知识库。

使用此前的研读计划和数据库，在原命令追加 --phase-every 4。外部桥接遇到study_phase请求时须按实际材料提供响应，再运行相同命令。首轮实际处理《逆天邪神》1至4、5至8、9至12单元及《凡人修仙传》1至4单元共4份阶段报告，10条候选线索，其中4条progressed、6条open，均未标记resolved。没有新增原文阅读覆盖；两本累计133547字符。新增4项专项测试，本地252项回归通过。仍无付费API实测，长篇大规模语义研读须由使用者配置模型并在本地运行。自动阶段归纳只是基础功能，原创验证、经验晋级和淘汰机制尚未完成。

## WorkBuddy 专用原著研读端（不绑定创作端）

新增 novelkit.study_client、skills/novelkit-study/SKILL.md 及 examples/workbuddy-study-mcp.json。WorkBuddy 仅承担原著研读与阶段归纳，原有 novel-studio、creative、写作模型配置及正式小说数据库均不改动。模型可在客户端实际手动切换；每条报告记录操作者声明的 WorkBuddy 模型标签，不认证模型身份、不调用客户端私有API、不将订阅转接为API。复用既有研读计划和数据库，候选研读观察不自动批准为写作经验。

先在仓库根目录运行（路径按实际修改）：

```powershell
python -m novelkit.study_client D:/NovelKitStudy/study_data/jobs.json status
python -m novelkit.study_client D:/NovelKitStudy/study_data/jobs.json --book 逆天邪神 next --model "Hy4 Flash"
```

使用示例 stdio MCP 配置，将清单及 PYTHONPATH 改成真实绝对路径，授权所选书；如已有连接器，合并单个服务器配置而非覆盖整个配置。三个工具 study_status、study_next(book,model)、study_submit(book,model,request_id,report)；每次只生成下一份原文或到期阶段请求，不预先批量生成有依赖的报告。报告须来自实际模型，校验原文、模型声明、版本、证据、顺序后提交。已入库可无损更换研读模型；重复及过期请求拒绝。不要同时用旧deep_study CLI写同一书。MCP会话默认最多12个不同请求、100000逻辑输入字符（含阶段归纳），可配置；只是进程内预算，进程重启后重置，不是客户端真实Token或积分限额。每次研读任务仍最多10000原文字符，多单元在同一客户端会话连续处理，并非一次模型调用处理10万字符。遇到截断使用CLI文件交换。

CLI fallback：next输出完整请求；根据request.system和request.payload实际研读，把 {"request_id":"...","report":{...}} 写入私有JSON文件，再执行同一清单/作品下 submit --model "Hy4 Flash" --response 文件。继续取下一请求。CLI每次单独运行，无跨调用会话预算。阶段间隔默认4，与现有数据库保持一致。未完成、被拒绝或预算暂停不能虚报覆盖。真实模型Token、费用、客户端长任务兼容性及文学质量仍需在用户WorkBuddy环境验证；本轮只完成本地stdio握手与工具调用测试、结构化验收和真实14书数据库下一请求定位，不新增已读单元。本地256项回归通过。

## 研读质量门与历史错误恢复（P0）

以下流程取代上一节的“结构校验即入库”，CLI `status`/`next`/`submit` 和 stdio MCP 工具名不变。

- `deep_study` 提交后是 `candidate_saved`，`new_units=0`。候选不会推进覆盖、供历史记忆检索或作为正式创作经验。
- 下一任务 `study_quality_review` 应在单独审核上下文阅读当前原文与候选。事实审动作、主体、因果、推断和原文切点；创作审机制、迁移、反事实和适用范围。审核 JSON 的 `report.request_id` 取 `request.payload.request_id`，提交外层仍使用 `request.request_id`。只在两轴通过时增加单元；阶段通过的 `new_phases` 单列。
- `study_rebuild` 提交空对象 `{}`；不需模型重新研读，只让保留旧稿作为当前依赖下的候选，随后仍须用原文审核。复核不通过才进入新生成；新的尝试会收到审核指出的修改项。
- `legacy_unreviewed_units` 旧版覆盖与 `formally_reviewed_units` 分列；`rebuild_queue_units` 记录待恢复单元。发现历史错误先备份并使用新版客户端：

```sh
python -m novelkit.deep_study history private/work.txt private/plan.json --db private/study.db --unit 14
python -m novelkit.deep_study quarantine private/work.txt private/plan.json --db private/study.db --unit 14 --reason '记录具体、可核查的不一致'
```

隔离不删除原报告、拒稿或审核历史；从最早错误向后保守移出有效投影，含受影响的阶段状态及归纳。继续用同一清单与计划复建，无须重读无关作品。不要混用旧客户端、直接改 SQLite 或提交私有输出。额外复核名单仅是抽查提示；CLI/MCP 工程测试不等于真实 WorkBuddy、跨模型或人工盲评。见 [持续维护台账](docs/novelkit-maintenance.md)。

### 按风险抽查和对照复核

```sh
python -m novelkit.study_reaudit private/work.txt private/plan.json --db private/study.db shortlist --sample-rate 5 --limit 3
python -m novelkit.study_reaudit private/work.txt private/plan.json --db private/study.db next --unit 14 --model '审核模型标签'
python -m novelkit.study_reaudit private/work.txt private/plan.json --db private/study.db submit --unit 14 --model '审核模型标签' --response private/extra-review.json
python -m novelkit.study_reaudit private/work.txt private/plan.json --db private/study.db compare --unit 14
```

在风险单元（分类含混、观察重复使用同一证据）中优先抽查，再补固定哈希抽样；原稿不改时重跑选样一致。默认每次最多列三项，已审活跃版本默认不重复排入，但可指定另一个真实模型标签对同一版本追加审核。没有外部自动调用：收到任务后，在实际选择的客户端从原文核验；输出同 P0 双轴审核，并复制内层和外层各自的 request_id。对照按版本展示结论、各事实项和创作项分歧，不把模型标签当认证或准确率。默认只存对照结果；维护者确定处置后可用原隔离命令，或在提交上显式加 `--quarantine-on-revise`，拒绝和隔离在同一事务提交。不要把这些私有审核文件提交 GitHub。

### 研读经验到原创试验

`study_craft` 复用现有创作经验、写作运行日志和 A/B 盲评。提炼内容是带条件的原创创作假设，不是原著续写，不得含原著引文。观察编号从 1 起。

```sh
python -m novelkit.study_craft --db private/creative.db --project YOUR_SLUG propose --file private/work.txt --plan private/plan.json --study-db private/study.db --unit 14 --observation 1 --lesson private/lesson.json
python -m novelkit.study_craft --db private/creative.db --project YOUR_SLUG copies --case 12 --control private/control.db --treatment private/treatment.db
# 在两个副本中以相同设定、模型、要求和预算正常走已有 V2 流程；分别保留正文和实际运行日志。
python -m novelkit.study_craft --db private/creative.db --project YOUR_SLUG blind --case 12 --control private/control.db --treatment private/treatment.db --start 1 --end 1 --out private/trial1
python -m novelkit.study_craft --db private/creative.db --project YOUR_SLUG record --out private/trial1 --rating private/readerA.json --rating private/readerB.json
```

lesson 使用已有创作案例字段 situation、weak、preferred、reason、tags；只从当前正式报告通过创作审核的观察提炼，禁止 evidence 原文。两个独立数据库副本分别默认禁用/启用该经验，正式库未发生试写。盲评准备核对已有 V2 日志的正文哈希和经验曝光：对照不得用，实验至少有一章用。除目标经验外由操作者控制相同条件，避免把同时换模型或剧情解释为经验造成的差异。每轮至少两份实际人工评分；同一正文对不可重复登记，两轮正向证据仅允许人工批准，不自动晋级；两轮负向即退役。原研读报告被隔离或来源库不可访问时，经验停止供正式检索。不要把过门禁当成文学效果已证实。

把私有库搬到另一台电脑后，可用 `study_craft --db ... --project ... relink --case ... --study-db ...` 重绑经验来源。只有计划 ID、正式报告版本及双审状态均一致才允许。复制到新机的实验副本请重新创建，不依据旧绝对路径手动修改库。

Dot 或其它外部客户端可使用同一研读桥，但用 `study_client 清单 --client Dot next ...` 或 `--client External` 标记真实操作入口；提交需沿用拿任务时的同一客户端标签和模型标签。这只是操作者声明，不认证模型身份，不绑定正式创作，也不代表使用了 WorkBuddy。
