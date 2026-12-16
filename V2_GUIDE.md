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
