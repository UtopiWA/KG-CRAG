## ADDED Requirements

### Requirement: Research questions receive original table values as source evidence

实时问答 SHALL 按用户问题选取可验证原文窗口，并有界恢复召回来源页上的原始表头、行、数值、单位和位置。系统 MUST 不再规划或执行程序数值运算；回答模型 MAY 据原始数值推导结果并说明方向、范围和单位，不得将推导结果伪装为原文报告值。表格恢复 MUST 不依赖问题关键词。

#### Scenario: User asks for a comparison of table results

- **WHEN** 用户提出包含排名或差值的信息需求
- **THEN** 系统提供已检索来源中的原始表格数值，由回答模型推导，回答携带原文引用

#### Scenario: Model provides invalid source selection

- **WHEN** 摘录或表格来源无法验证
- **THEN** 拒绝该选择，保留可验证原始证据，不重复抄写长摘录，不生成虚构事实

#### Scenario: Supplementary retrieval finds a numeric table

- **WHEN** 内部补查获得新的来源和表格
- **THEN** 在重评充分性前执行同样的原文选择和原始表格提供流程，用量纳入公开摘要

### Requirement: Source enrichment and graph snapshots remain verifiable

系统 SHALL 从活动索引的同版本语料补相邻原文，允许 Graph 在初检提供经过来源验证的证据。缓存变化后新请求 SHALL 使用刷新后的图版本，进行中的请求 MUST 保持自身快照。引用窗口 SHALL 保留来源标识，并提供附近页原文定位；匹配失败不得妨碍阅读。

#### Scenario: Graph cache changes between requests

- **WHEN** 来源和版本匹配的新事实缓存出现
- **THEN** 后续请求刷新图快照并记录自身图版本，不在普通问答中执行批量抽取

#### Scenario: Citation text appears on a nearby page

- **WHEN** 引用摘录无法匹配当前页但可匹配附近页
- **THEN** 阅读器跳转实际页并尝试高亮，无法定位时继续提供原文阅读
