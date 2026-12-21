# NovelKit 创作研究知识包 · 2026-12-21

面向 Gemini、ChatGPT、Claude 等模型的可移植知识层，覆盖 2026-12-18 至 21 日（北京时间）的已恢复研究。目标是验证能否写出读者愿意追读的原创小说，而非增加写作限制。**所有创作经验仍为候选，不是正式规则。** 不需要运行 NovelKit 引擎即可使用。

## 使用入口

1. 先阅读 [WRITING_GUIDE.md](WRITING_GUIDE.md)，按新作品题材和当章实际问题选用经验，不全量注入。
2. [RESEARCH_SUMMARY.md](RESEARCH_SUMMARY.md) 是四天的证据、反例及局限；[experiences.jsonl](experiences.jsonl) 为 33 条归并后的跨主题候选，包含条件、反例、来源及状态。
3. [legacy_db_candidates.jsonl](legacy_db_candidates.jsonl) 是从历史 practice.db 的 10 条 pending craft_case 记录作人工概括，保留行号；与主题条目可能重叠，不代表额外10项独立验证。
4. [research_metrics.json](research_metrics.json) 保存实际研究统计，[sources.json](sources.json) 保存私有证据来源索引；不含原著或私有数据库内容。
5. [VALIDATION_PROTOCOL.md](VALIDATION_PROTOCOL.md) 给出跨模型试写与评价方案。
6. 可用 Python 3 标准库执行 `python knowledge/research-2026-12-21/build_knowledge_db.py` 生成独立 SQLite 知识库；JSONL 是可版本控制的源数据。它不是正式 NovelKit 数据库，不覆盖旧库。

## 数据边界

公开仓库仅发布通用研究概括、抽象实验结果、状态统计和知识结构。原著全文/摘录、未公开原创正文、数据库原始行、请求响应、密钥、服务器信息、私人路径一律不进入公开 Git。来源索引指向私有工作区，不代表公开可下载。旧编号采用研究来源语境：R01–R11 为第一阶段，R05-01 等为专题编号，R10-01 等为后续聊天专题，不把不同命名空间的编号混用。本包主题ID K01... 独立于既有工程ID。

不修改 main 中既有代码，不把候选自动批准，不把本包接入默认创作流程。局限详见报告。若发现原始报告缺失或后续反例，追加版本而非伪造证据。
