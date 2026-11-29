## ADDED Requirements

### Requirement: 按问题组织有来源的表达块

系统 MUST 保留合法结论正文的内部 Markdown 换行，MUST NOT 因 facet 相同把所有结论强行拼为一个自然段。生成 Prompt MUST 允许按问题选择段落、小标题、列表、表格或公式，MUST NOT 要求逐项概述全部召回来源；未采用来源不需要引用。所有事实块仍 MUST 通过既有引用、facet 绑定和核查。

#### Scenario: 单主题包含多个解释段落

- **WHEN** 模型返回同一 facet 下多个有来源的解释块或块内多行 Markdown
- **THEN** 系统保留换行并分段，引用保留各自来源，不抹平为长段

#### Scenario: 忽略低相关候选

- **WHEN** 结论只用部分候选来源，且已覆盖必需 facet
- **THEN** 系统不因未引用其他候选而拒绝，不要求模型凑齐所有来源

#### Scenario: 格式不能绕过引用约束

- **WHEN** Markdown 结论包含未知引用或未受引用支持的 facet
- **THEN** 系统仍拒绝该回答
