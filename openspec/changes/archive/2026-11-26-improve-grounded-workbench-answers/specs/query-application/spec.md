## ADDED Requirements

### Requirement: Citation fragments distinguishable within the same paper

工作台 SHALL 按论文归并同一篇文章的引用，并保留每条引用的原编号和可用位置。API MAY 为引用提供长度有界的内部证据短摘录。旧结果缺少摘录时仍须可恢复。

#### Scenario: Two excerpts cite the same page

- **WHEN** 一个答案引用同一论文同页的两个不同证据片段
- **THEN** 论文标题只展示一次，两个片段分别使用答案中的引用编号
- **AND** 证据详情可用编号、位置和各自的短摘录区分，原文链接仍可按页打开

### Requirement: Follow-ups retain the conversation topic explicitly selected by the user

会话解析 MUST 优先保留用户明确讨论且可确认的主体。系统不得因为上一轮回答引用了辅助来源就改变主体。不能在近期窗口确定对象时 MUST 澄清。

有同会话可用历史时，实时应用 SHALL 优先用一次有时限和输出限额的小模型或低推理强度模型判定是否需要改写或澄清。模型输入只含本轮问题和有界的用户问题线索。模型不可用、超时或输出无效时，使用保守的本地规则降级。独立问题保留原文。

#### Scenario: Follow-up concerns benchmark limitations rather than model limitations

- **WHEN** 用户询问 AgentBench 的评估范围并追问「它还存在哪些局限」
- **THEN** 本次查询以 AgentBench 本身的局限为目标，页面继续显示原问题
- **AND** 上一轮提及的受测模型和辅助引用不改变该查询主体

#### Scenario: Rewrite provider is unavailable or yields invalid output

- **WHEN** 一次有界解析调用失败、超时或返回非法结构
- **THEN** 应用不重试，只按本地规则安全解析，否则请求澄清
- **AND** 已取消的查询不会继续检索或写入已验证结果
