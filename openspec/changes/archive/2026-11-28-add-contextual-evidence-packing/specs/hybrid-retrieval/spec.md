## ADDED Requirements

### Requirement: Contextual evidence packing preserves source identity

系统 SHALL 在原文证据之外携带论文与章节上下文，按段落边界装配回答上下文并减少重复。来源 ID、原文和引用归属 MUST 保持可追溯。旧索引缺少标题时 SHALL 继续可用。

引用摘录 SHALL 来自模型实际接收的原文窗口。新增摘录字段 MUST 可选，既有历史结果缺少该字段时沿用原有展示。

#### Scenario: 长证据选择后面的段落

- **WHEN** 字符预算使回答上下文选择了原片段后面的完整段落
- **THEN** 回答引用摘录与该窗口一致，同时保留原始 Evidence 和来源标识

引用摘录 SHALL 来自模型实际接收的原文窗口。新增摘录字段 MUST 可选，既有历史结果缺少该字段时沿用原有展示。

#### Scenario: 长证据选择后面的段落

- **WHEN** 字符预算使回答上下文选择了原片段后面的完整段落
- **THEN** 回答引用摘录与该窗口一致，同时保留原始 Evidence 和来源标识

#### Scenario: 正常操作

- **WHEN** 长片段包含重复段落
- **THEN** 保留完整段落窗口并记录来源，达到字符预算时安全截断

#### Scenario: 数据缺失或达到限制

- **WHEN** 输入不完整、服务失败或达到配置上限
- **THEN** 返回有界、可诊断的降级结果，保持既有来源与数据可用
