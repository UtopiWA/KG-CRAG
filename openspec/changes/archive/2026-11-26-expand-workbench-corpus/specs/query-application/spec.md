## ADDED Requirements

### Requirement: Workbench library prioritizes and expands indexed documents

工作台 SHALL 在分页前把已入活动索引的论文放在前面。扩充 SHALL 使用有界的本地候选构建与既有校验、启用和回退路径。

#### Scenario: Documents span multiple pages

- **WHEN** 文献库同时存在已索引和未索引论文
- **THEN** 已索引论文在分页前排序，组内顺序稳定

#### Scenario: A curated local batch is activated

- **WHEN** 从现有本地论文构建批量候选
- **THEN** 原稿保持不可变，向量和关键词索引针对同一语料快照
- **AND** 只有运行时校验通过后才启用，旧快照仍可恢复
