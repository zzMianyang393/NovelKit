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
