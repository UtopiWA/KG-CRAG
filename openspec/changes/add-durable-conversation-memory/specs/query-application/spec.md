## ADDED Requirements

### Requirement: Conversation context includes grounded recent answers and durable summaries

系统 SHALL 使用同会话近期完整问答及有界滚动摘要理解追问，摘要 MUST 绑定真实成功轮次。历史和摘要 MUST NOT 替代本轮检索证据。旧会话 SHALL 保持可读，失败、取消及其他会话信息 MUST 被隔离。

#### Scenario: Follow-up refers to an answer item

- **WHEN** 用户要求展开刚才回答中的某一点
- **THEN** 改写输入包含近期答案，使当前问题能明确指向对应内容

#### Scenario: Long conversation is resumed

- **WHEN** 较早轮次已经压缩且应用重启
- **THEN** 复用持久摘要并按需补充原轮次线索，不重复压缩同一范围

#### Scenario: Summary generation fails or session is deleted

- **WHEN** 模型失败、取消或会话删除
- **THEN** 保留已有历史或级联删除，不写入无依据或跨会话摘要

### Requirement: Completed conversation diagnostics survive restart

系统 SHALL 保存最终会话结果对应的脱敏 Trace，以便重启后诊断阶段预算；旧轮次缺少 Trace 时 SHALL 明确保留该边界。

#### Scenario: Inspect a past failure after restart

- **WHEN** 服务内存中已经没有本轮 Trace
- **THEN** 可读取同轮次持久诊断，缺失时不伪造原因
