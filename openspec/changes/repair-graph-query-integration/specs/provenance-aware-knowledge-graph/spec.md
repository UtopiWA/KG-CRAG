## ADDED Requirements

### Requirement: Graph actions resolve question mentions against active graph entities

图工具 SHALL 从问题中匹配已知实体名称作为种子，按当前活动语料构图。未知或有歧义的实体 MUST 保守返回空结果，查询和实体数量 MUST 有界。

#### Scenario: 正常操作

- **WHEN** 问题提及已知方法或论文
- **THEN** 通过已知实体进入固定图查询模板并返回可溯源 Evidence

#### Scenario: 数据缺失或达到限制

- **WHEN** 输入不完整、服务失败或达到配置上限
- **THEN** 返回有界、可诊断的降级结果，保持既有来源与数据可用
