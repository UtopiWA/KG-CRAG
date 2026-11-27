## ADDED Requirements

### Requirement: 检索过程区分目标要点与实际查询

公开补查摘要 SHALL 提供真实执行的渠道查询，界面 SHALL 与目标要点分开展示。来源类别 SHALL 按首次出现顺序去重，执行次数 SHALL 由动作和 Trace 保留，旧历史缺少查询时 MUST 不虚构内容。

#### Scenario: 同一渠道被初检与补查使用

- **WHEN** Hybrid 被初检及补查各调用一次
- **THEN** 来源列表只显示一次 Hybrid，补查列表保留该轮实际语义与关键词查询
