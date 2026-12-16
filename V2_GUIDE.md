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
