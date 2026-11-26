## ADDED Requirements

### Requirement: Streaming workbench queries remain verified and cancellable

实时工作台 SHALL 通过独立 POST 流传输阶段状态与已验证正文。单次 JSON API MUST 保持兼容。

#### Scenario: Successful streamed conversation turn

- **WHEN** 用户发送实时问题
- **THEN** 工作台能在完成前接收阶段状态，校验后接收正文片段和一个最终响应
- **AND** 会话只保存一次规范回答和引用

#### Scenario: Streaming request is interrupted

- **WHEN** 用户停止查询、删除会话或连接断开
- **THEN** 终止在途任务并释放本轮运行槽
- **AND** 未完成内容不得写入成功历史

### Requirement: Long conversations retain bounded topic clues

应用 SHALL 在保存完整可展示历史时，仅从同会话挑选有界的早期用户问题线索。早期历史 MUST NOT 作为事实证据。

#### Scenario: A topic exits the recent context window

- **WHEN** 长会话追问仍依赖先前讨论的对象
- **THEN** 可将少量匹配或最近的早期线索一同交给本轮改写
- **AND** 一次上下文改写仍使用有界的输入，不额外请求历史摘要

## MODIFIED Requirements

### Requirement: 有界的会话内追问

只有显式指定有效会话的实时查询 MAY 使用会话上下文。系统 MUST 从该会话最近的成功轮次有界提取主题线索，MAY 按长会话规则补充同会话早期的用户问题线索。回放、取消或错误轮次 MUST NOT 用于本轮会话解析，历史内容 MUST NOT 作为本轮事实证据。

#### Scenario: 可消解的近期论文指代

- **WHEN** 用户追问同会话最近讨论的唯一论文
- **THEN** 系统用补全主体后的问题进行本轮检索和证据验证，界面与历史保留用户原问题

#### Scenario: 新问题与有歧义的追问

- **WHEN** 用户明确提出独立问题，或可用的同会话线索仍无法确定追问主体
- **THEN** 独立问题保持原文，缺少明确主题的追问返回澄清提示
- **AND** 服务不从其他会话补全对象，也不把历史结论用作本轮事实证据

#### Scenario: 现有单轮请求和固定回放

- **WHEN** 客户端省略会话 ID 或运行既有固定回放
- **THEN** 查询沿用原行为且不读取或写入会话历史

### Requirement: Follow-ups retain the conversation topic explicitly selected by the user

会话解析 MUST 优先保留用户明确讨论且可确认的主体。辅助引用不得改变主体。近期问题和有界早期线索仍无法确定对象时 MUST 澄清。

有同会话可用历史时，实时应用 SHALL 优先用一次有时限和输出限额的小模型或低推理强度模型判定是否需要改写或澄清。模型输入只含本轮问题和有界的用户问题线索。模型不可用、超时或输出无效时，使用保守的本地规则降级。独立问题保留原文。

#### Scenario: Follow-up concerns benchmark limitations rather than model limitations

- **WHEN** 用户询问 AgentBench 的评估范围并追问「它还存在哪些局限」
- **THEN** 本次查询以 AgentBench 本身的局限为目标，页面继续显示原问题
- **AND** 上一轮提及的受测模型和辅助引用不改变该查询主体

#### Scenario: Rewrite provider is unavailable or yields invalid output

- **WHEN** 一次有界解析调用失败、超时或返回非法结构
- **THEN** 应用不重试，只按本地规则安全解析，否则请求澄清
- **AND** 已取消的查询不会继续检索或写入已验证结果
