# DEV03：创作事件记忆隔离与有界重建

此功能只针对 `story_state_v2` 的事件及其显式因果、人物认知引用。原著研读库的 `deep_study` 隔离流程不变；旧版角色字段、摘要、伏笔、知识案例、已写正文不在本轮自动修复范围。先备份私有数据库，人工核对原文和错误，不要提交私有日志。

```sh
python -m novelkit.story_repair --db private/book.db --project BOOK preview --event 15:2
python -m novelkit.story_repair --db private/book.db --project BOOK quarantine --event 15:2 --version VERSION_FROM_PREVIEW --reason '记录实际错误及原文依据'
python -m novelkit.story_repair --db private/book.db --project BOOK status
python -m novelkit.backfill --db private/book.db --project BOOK --from 15 --to 20
python -m novelkit.backfill --db private/book.db --project BOOK --from 15 --to 20 --apply
```

`preview` 和 `status` 只读。隔离要求预览中的完整版本摘要和明确原因，在事务内复核当前版本；重复隔离幂等。隔离日志写入已有 `run_log`，不升级数据库版本，不删除旧快照。原错误事件、依赖它的事件与认知不再进入有效结构化故事记忆，独立且版本有效的事件仍保留。事件语义版本不包含证据字符串：仅换引文或重放同一错误断言不能解除隔离。事件重新抽取后仍需核对原文，代码无法证明新的语义正确。

重建复用已有 `backfill`，每次最多20章，默认检查，`--apply` 需实际模型；离线演示模型禁止写入。先重建上游再处理下游；默认跳过 `current` 章节。重建是按受影响章节重新抽取，不是逐事件模型修补。既有历史正文版本前缀校验保留；改写正文仍可能使后续整个快照失效。没有版本绑定的旧外部引用在隔离后保守失效，可能多报。

`review_only_chapters` 是新抽取日志中曾提供、但未必显式引用失效事件的上下文风险，不自动认定为错误。`legacy_untracked_chapters` 是隔离章节之后缺少该记录的旧快照。可核查后对这些章节显式使用 `backfill --apply --recheck-exposed` 重新抽取；这不是独立事实审核。仅追踪结构化事件输入，不能覆盖人物认知、完整正文、摘要、其他提示或模型内部隐式影响。无风险记录也不代表没有污染。其他记忆模块和已经写成正文的影响需要单独检查。
