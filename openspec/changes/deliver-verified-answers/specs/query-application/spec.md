## ADDED Requirements

### Requirement: 渐进正文必须是最终核查答案的前缀

工作台 SHALL 先完成生成和全部核查，再逐步展示最终文本，MUST 不交付或重播未核查草稿。每步正文 MUST 只增长为同一最终答案的前缀，段落与引用投影保持一致，不产生额外模型调用。

#### Scenario: 首稿重试后才通过

- **WHEN** 生成或检查触发重试
- **THEN** 用户只见阶段进度，最终确定后逐步显示同一最终正文

#### Scenario: 用户停止渐进展示

- **WHEN** 最终答案已经完成而用户点击停止显示
- **THEN** 直接显示完整结果，历史仍为成功，不丢弃或取消已完成答案

#### Scenario: 生成期间关闭连接

- **WHEN** 最终结果尚未完成时页面关闭或取消
- **THEN** 沿用现有取消语义，不建立断线续接任务，继续保持单用户

## MODIFIED Requirements

### Requirement: Streaming workbench queries remain verified and cancellable

实时工作台 SHALL 通过独立 POST 流传输阶段状态与最终已核查结果，MUST 不交付未经核查的模型草稿。客户端 MAY 基于唯一最终答案模拟渐进展示。单次 JSON API MUST 保持兼容。

#### Scenario: Successful streamed conversation turn

- **WHEN** 用户发送实时问题
- **THEN** 工作台在完成前接收阶段状态，完成全部核查后接收唯一最终响应并按同一文本逐步展示
- **AND** 会话只保存一次规范回答和引用

#### Scenario: Streaming request is interrupted

- **WHEN** 用户在最终生成完成前停止查询、删除会话或断开连接
- **THEN** 终止在途任务并释放运行槽，不将未完成内容写入成功历史
- **AND** 已经完成的结果停止展示时保留完整答案，不倒退为取消

## REMOVED Requirements

### Requirement: Answer drafts stream during model generation

**Reason**: 用户明确要求只展示最终核查文本，原先强制原生草稿的行为与之冲突。

**Migration**: API 只交付阶段与最终结果，前端渐进展示最终文本；Provider 原生流接口可供内部使用，普通 JSON 查询不变。

