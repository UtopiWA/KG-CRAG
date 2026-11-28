## MODIFIED Requirements

### Requirement: Live sufficiency is based on verified semantic support

实时模式 SHALL 由模型判断证据对需求的语义支持，程序 MUST 验证证据来源、标识及输入绑定；模型提供摘录时 MUST 验证逐字来源，但不得强制复制长摘录。仅词项相关 MUST NOT 直接视为充分。模型评估不可用 SHALL 记录执行失败并停止，不得冒充文献缺失启动补查。离线规则模式 SHALL 保持可用。

#### Scenario: Related text does not answer the question

- **WHEN** 文本包含问题实体但没有所需定义或结论
- **THEN** 语义评估将对应需求保留为缺口，工作流按配置补查或保守停止

#### Scenario: Supplementary evidence resolves a gap

- **WHEN** 补查返回真实支持片段
- **THEN** 使用相同语义门禁重评，并根据更新后的结构化覆盖状态回答

#### Scenario: Compact semantic verdict binds known sources

- **WHEN** 模型返回充分需求、已提供的来源 ID 和支持理由而未复制长引文
- **THEN** 程序验证输入绑定后保留判断，未知 ID 或不匹配摘录不得作为支持

#### Scenario: Assessment is unavailable

- **WHEN** 语义模型返回截断、非法结构或服务错误
- **THEN** 不以知识缺失触发重复研究，记录可诊断的执行失败并有界停止
