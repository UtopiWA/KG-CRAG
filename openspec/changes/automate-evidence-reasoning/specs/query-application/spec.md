## ADDED Requirements

### Requirement: Research questions automatically select and compute source evidence

实时问答 SHALL 按用户问题选取可验证原文窗口并按需自动执行表格升降序、差值、比例、相对提升、均值和总和，用户无需指定程序行列。计算 MUST 由程序验证和执行，保留表名、行列、单位与原文位置。异常或不确定的操作 MUST 拒绝，保留检索证据和可诊断状态，不得把失败计算当作事实。

#### Scenario: User asks for a comparison of table results

- **WHEN** 用户提出包含排名或差值的信息需求
- **THEN** 系统选择已检索来源中的表格并执行受控计算，回答携带原文引用

#### Scenario: Model provides invalid source selection

- **WHEN** 摘录或表格行列无法验证
- **THEN** 拒绝该选择，允许有界纠正；仍失败时保留原始证据，不生成虚构事实

#### Scenario: Supplementary retrieval finds a numeric table

- **WHEN** 内部补查获得新的来源和表格
- **THEN** 在重评充分性前执行同样的原文选择和计算流程，用量纳入公开摘要

### Requirement: Source enrichment and graph snapshots remain verifiable

系统 SHALL 从活动索引的同版本语料补相邻原文，允许 Graph 在初检提供经过来源验证的证据。缓存变化后新请求 SHALL 使用刷新后的图版本，进行中的请求 MUST 保持自身快照。引用窗口 SHALL 保留来源标识，并提供附近页原文定位；匹配失败不得妨碍阅读。

#### Scenario: Graph cache changes between requests

- **WHEN** 来源和版本匹配的新事实缓存出现
- **THEN** 后续请求刷新图快照并记录自身图版本，不在普通问答中执行批量抽取

#### Scenario: Citation text appears on a nearby page

- **WHEN** 引用摘录无法匹配当前页但可匹配附近页
- **THEN** 阅读器跳转实际页并尝试高亮，无法定位时继续提供原文阅读
