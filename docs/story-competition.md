# DEV06：整书、卷与剧情级创意竞争（预案模式）

保留现有单章 creative_competition 和 V2 正文验收。新增 `story_competition` 独立入口，采用三次模型任务：生成三案、匿名选稿、展开胜出方案。若选稿没有胜出者或报告存在机制重复，输出 blocked，停止，不生成大纲。整书级考察卖点、长期愿望、阶段兑现与删减压力；卷级考察阶段目标、高潮与处境变化；剧情级考察连续事件、人物行动和后果。单章新增规范化文本重复拦截（仅处理空格、标点、大小写等表面变化）。高层选稿另要求逐对比较机制和对应提案的逐字证据；这些检查不能保证真实语义差异或文学质量。

简报为 UTF-8 JSON，例如 `data/story-brief.json`：

```json
{"genre":"玄幻","premise":"普通修士经营旧货铺","goal":"开篇确立阅读期待","canon":["无系统"],"constraints":["不得改写已确认事实"]}
```

```sh
python -m novelkit.story_competition --scope book --brief data/story-brief.json --count 5 --out data/book-proposal.json
python -m novelkit.story_competition --scope volume --brief data/story-brief.json --db data/novel.db --project BOOK --start 21 --count 10 --out data/volume-proposal.json
python -m novelkit.story_competition --scope arc --brief data/story-brief.json --db data/novel.db --project BOOK --start 21 --count 5 --out data/arc-proposal.json
```

`--db` 与 `--project` 必须同时提供，使用只读数据库，起始章必须为最后一章已有正文之后的下一章；整书模式不适用于已有正文的项目。沿用现有上下文装配（其中摘要和大纲不必然是已核实事实），提供目标区间已有大纲以便比较。无数据库时由作者提供已确认事实。每次只展开1至20章近期大纲，长线阶段不是完整百万字大纲。每轮正常最多三次逻辑模型任务，仍受真实模型接口内部重试和预算约束。不提供断点续跑，不允许离线演示冒充真实创作。没有可用 API 时只能执行工程测试。

输出含 request、pitches、selection、stages、chapters；status=proposed 表示待审阅，不表示已入库或通过文学验收。chapters 使用现有大纲字段。人工核对故事、版本、目标章节是否仍未写作后，才可用现有 outline 导入命令；本模块不会自动导入、修改数据库、覆盖原报告或绕过 V2 门禁。输出包含项目私有上下文，放入本地忽略目录，不提交 GitHub。匿名比较仅隐藏候选 ID 和原始顺序，不代表独立模型或真人盲评。
