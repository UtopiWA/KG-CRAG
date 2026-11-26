## ADDED Requirements

### Requirement: Verified answer prose follows the user's question

生成和可选语义检查 SHALL 以用户问到的对象和方面为范围。最终文本 MUST 从已绑定证据的结构化结论构造，保留原引用关系。

#### Scenario: Related excerpts contribute to a coherent answer

- **WHEN** 多条证据支持同一个主题或互补结论
- **THEN** 系统提示模型按用户问题组织和归纳证据
- **AND** 输出渲染连贯排列同主题结论，保留主题段落和必要的列表

#### Scenario: Evidence mentions a related object outside the question's scope

- **WHEN** 候选证据同时含有目标基准的局限和受测模型各自的弱点
- **THEN** 生成 Prompt 只要求回答基准本身，可以引用有证据的一般性解释
- **AND** 启用语义检查时检查超出当前问题主体的结论
