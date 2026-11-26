## MODIFIED Requirements

### Requirement: 保守停止、检查点与脱敏 Trace

最终结果 MUST 保存回答终止时的 Evidence requirement、facet assessment、阻断冲突和内部动作历史。Trace MUST 以有限类别区分 Provider 请求、JSON、Schema、引用和绑定失败，并记录本次用量是否估算；Provider 请求失败还 MUST 在可获得时记录安全的 retryable、HTTP 状态码和异常类型，不得保存完整 Prompt、原始 Provider 响应、凭据或私有推理。回答生成失败的最终停止类型 MUST 为 `generation_failed`，内部详情不得被泛化为无从定位的 `remediation_failed`。

#### Scenario: Web 禁用或失败时明确知识边界

- **WHEN** 内部知识缺失但 Web 被禁用、无可信结果、超时或 Provider 失败
- **THEN** 系统 MUST 返回可验证的保守结果，列出已支持结论、缺失 facet、Web 状态和有限错误，不得伪造答案或隐藏为普通无命中

#### Scenario: Web 返回目标论文的英文摘要

- **WHEN** 中文复合问题的可信 Web 结果以英文标题或摘要明确命中可区分的目标项目名，但单条摘要没有重复问题中的全部子组件名或中文术语
- **THEN** 系统 MUST 允许以目标主实体建立待检查的外部 facet 绑定，将标题和摘录一并交给回答与 Critic；普通分类词、相似项目名或不满足短缩写消歧的结果不得获得该绑定

#### Scenario: 学术主来源与项目页同时命中

- **WHEN** 同一次 Web 搜索中，arXiv、论文站或学术数据库与 GitHub 等项目页都被判定可覆盖同一 facet
- **THEN** 系统 MUST 只让学术主来源获得该 facet 的回答绑定，并从生成上下文排除未绑定的次要结果；只有没有匹配主来源时项目页才可作为受检查的兜底证据

#### Scenario: 搜索摘要只有页面元数据

- **WHEN** 可信搜索结果命中目标论文，但普通搜索摘要只包含标题或页面元数据
- **THEN** 单次受控搜索请求 MUST 优先携带目标实体和 facet 证据词，并 MAY 请求同一结果的有界纯文本正文；转换器只截取目标实体附近正文和相关搜索片段，仍受单条与总外部上下文上限约束

#### Scenario: Critic 识别内部来源不支持结论

- **WHEN** 内部充分性曾被判为通过，但语义 Critic 指出候选存在不支持、来源错配、facet 错配或错误归因，且请求已允许可用 Web
- **THEN** 系统 MUST 把受影响的候选 facet 恢复为证据缺口，并 MAY 将唯一补救轮次用于受控 Web，而不得直接把同一错误内部证据重新表述后接受
- **AND** Critic 的有界上下文 MUST 优先保留候选实际引用的 Evidence 及原引用编号，不得因截取未引用的前序结果而遗漏被检查来源
- **AND** 若首轮 Critic 已消费唯一 Critic 预算，Web 后 MUST 执行完整确定性引用与 facet 检查，不得再次调用 Critic 并伪装成预算内操作

#### Scenario: Critic 使用单层 JSON 围栏

- **WHEN** Critic 只用单层 `json` Markdown 围栏包裹一个满足 Schema 与 ID 约束的 findings 对象
- **THEN** 系统移除围栏后执行完整校验；围栏外说明、未知 ID、未知 code 或非法字段仍必须失败

#### Scenario: 有效检查点恢复不重复调用

- **WHEN** 同一运行身份已有通过哈希和模式校验的生成、Critic 或 Web 检查点
- **THEN** 系统 MUST 复用已完成阶段并从首个缺失阶段继续，对应 Provider 调用和 Token 计数不得再次增加

#### Scenario: 检查点不兼容或发布失败

- **WHEN** 输入、配置、Prompt、Provider、模型或数据版本变化，或检查点序列化、回读校验和原子替换失败
- **THEN** 系统 MUST 拒绝不兼容缓存或返回结构化持久化错误，清理临时产物且不得留下可识别为成功的半写结果

#### Scenario: 回答生成无法解析

- **WHEN** Provider 已返回非法 JSON，且结构重试未成功或无法预留预算
- **THEN** 最终停止类型为 `generation_failed`，Trace 记录 `invalid_json` 和用量来源，公共结果不包含原始内容

#### Scenario: 回答阶段二次检索更新状态

- **WHEN** 回答反思执行内部二次检索并更新覆盖矩阵、冲突、选定 Evidence 或动作历史
- **THEN** 最终结果保存更新后的状态，使 API 和 UI 能展示与停止原因一致的 facet 和动作

#### Scenario: 内部证据充分但首稿结构不合法

- **WHEN** 已有足够内部证据，首个回答的 JSON、Schema 或引用结构不合法，且下一次调用仍可预留
- **THEN** SHALL 对同一证据尝试一次简短的结构修复并记录安全分类
- **AND** 不得追加检索或超过两次生成的阶段上限

#### Scenario: 重写失败时仅保留首稿中的可核实部分

- **WHEN** 首稿已经检查，且同证据重写因模型请求或结构错误未得到候选
- **THEN** SHALL 保留安全可核实的首稿子集和原引用，并保留 `generation_failed` 停止类型
- **AND** 无法定位的语义错误不得让受影响结论进入保守结果
