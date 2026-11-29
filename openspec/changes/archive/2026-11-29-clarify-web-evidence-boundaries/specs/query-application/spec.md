## ADDED Requirements

### Requirement: 完整呈现网页补证动作

应用 MUST 将实际 Web 补证汇总为补查动作，展示实际查询、目标要点、结果和覆盖数量及完成/无支持/失败状态。无结果或失败 MUST NOT 因没有外部 Evidence 而消失。新增字段 MUST 兼容旧历史，普通页面只显示安全中文说明。

#### Scenario: 搜索有结果但无覆盖

- **WHEN** Web 返回候选但没有要点获得支持
- **THEN** 补查列出查询、候选数和未获支持状态，不显示为成功补足

#### Scenario: 搜索失败或未用模型规划

- **WHEN** 实际搜索失败，或使用确定性查询
- **THEN** 过程仍列出实际 Web 尝试与安全状态

### Requirement: 检索覆盖与最终核查分开展示

应用 MUST 以安全类别解释最终核查失败，新增 validation_codes 字段 MUST 兼容旧响应。最终来源核查未通过的要点 MUST NOT 继续以已确认状态展示；MUST NOT 公开模型原始核查理由、Prompt 或上游响应。

#### Scenario: 搜索成功但回答被拒绝

- **WHEN** 网页补查成功且最终核查报告 source_mismatch
- **THEN** 页面保留成功补查事实，同时显示来源对应未通过核查及待确认要点，不能只给出无原因的泛化结束提示
