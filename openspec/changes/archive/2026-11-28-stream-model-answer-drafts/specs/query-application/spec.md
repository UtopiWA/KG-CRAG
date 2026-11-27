## ADDED Requirements

### Requirement: Answer drafts stream during model generation

流式查询 SHALL 在模型生成期间交付可展示正文草稿，MUST NOT 仅在完整结果返回后模拟流式。最终校验结果 SHALL 替换草稿，历史只保存最终结果。原始 JSON、思考和工具输入 MUST NOT 进入草稿正文。

#### Scenario: Provider emits text over several chunks

- **WHEN** 答案生成尚未结束但已经产生可解析正文
- **THEN** 客户端收到草稿事件并更新页面，随后由最终结果确认正文及引用

#### Scenario: Retry, cancellation or error

- **WHEN** 当前生成被重试、停止或失败
- **THEN** 清理旧草稿，关闭流，不将未核对内容写入历史

#### Scenario: Provider lacks streaming support

- **WHEN** Provider 明确不支持原生流
- **THEN** 使用有界的普通生成回退，最终结果和用量保持可诊断
