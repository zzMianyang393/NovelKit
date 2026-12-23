# DEV05：按需创作知识

沿用 craft_case、人工审批及来源有效性校验，不迁移数据库。已有无 scope 的案例仍使用原来的相关性排序。新案例可选 scope：genres 与项目 genre 完全匹配，triggers 至少命中一个，exclude 命中任一则排除，均忽略大小写。空列表不限制。这是字面匹配，不是语义判断。V2 将题材与大纲分别传入；适用条件和反例随案例进入字符预算，可全部不用。

旧包33条候选保留；12月23日包6条是后续研究摘要，与旧包重叠，不是独立证据。不自动导入任何作品，不自动批准。显式选择一条并设置触发词：

```sh
python -m novelkit.craft_memory --db private/book.db --project BOOK import-research knowledge/research-2026-12-23/experiences.jsonl --pack research-2026-12-23 --id S05 --trigger 奖励 --trigger 夺冠 --genre 玄幻
python -m novelkit.craft_memory --db private/book.db --project BOOK list
```

人工核对证据后才使用原有 approve 命令。人工批准不证明文学增益。既有研读关联案例继续受来源及盲评门禁约束。导入不复制 evidence 或私有正文；只保留抽象结论、适用条件、反例、证据等级及来源编号。相同内容和范围重复导入保留状态；不同范围产生新候选，需重新审核。

craft_case_limit 限制普通案例数量，作者审美 profile 独立计数；craft_context_chars=0 禁用该补充上下文。案例 ID 进入原有日志，仅证明提供给模型，不证明模型使用。预算为 JSON 字符数，不是 Token。不得把参考经验当成必须执行的事实。
