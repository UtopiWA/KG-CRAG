## ADDED Requirements

### Requirement: Live sufficiency is based on verified semantic support

实时模式 SHALL 由模型判断证据对需求的语义支持，程序 MUST 验证证据来源、标识和逐字摘录。仅词项相关 MUST NOT 直接视为充分。模型失败 SHALL 保守标记不足，并记录可诊断状态。离线规则模式 SHALL 保持可用。

#### Scenario: Related text does not answer the question

- **WHEN** 文本包含问题实体但没有所需定义或结论
- **THEN** 语义评估将对应需求保留为缺口，工作流按配置补查或保守停止

#### Scenario: Supplementary evidence resolves a gap

- **WHEN** 补查返回真实支持片段
- **THEN** 使用相同语义门禁重评，并根据更新后的结构化覆盖状态回答

### Requirement: Evidence preparation avoids unnecessary context amplification

系统 SHALL 在配置内按问题选择子窗口，保留父片段标识与限定，避免普通定义题默认加载大量相邻全文和无关表格。模型用量与预算不足 SHALL 可追踪，失败不得伪造实际用量。

#### Scenario: A short definition question

- **WHEN** 用户询问某方法是什么
- **THEN** 研究服务优先传入相关句段，原文标识保持稳定，无需重建索引
