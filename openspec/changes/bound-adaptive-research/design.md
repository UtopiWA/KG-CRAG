# 设计

单请求派生深度配置，不修改共享 Runtime。快速、标准、深入分别限制来源与上下文、表格页数及补查；普通单需求跳过额外 facet 模型。研究准备默认程序窗口，深入模型只输出 source_ids，避免抄录失败重试。语义模型输出已有来源 ID 与支持判断，可选短引文仍须验证，输入本身绑定真实来源。

Provider 可选 structured_output，应用内 JSON 请求启用；DeepSeek 模型通过官方 thinking.type=disabled 控制关闭思考，并发送 response_format=json_object。通用 Provider 默认保持原行为。记录 finish_reason、实际 usage 及解析失败，缺失 usage 时估算，不把最坏预留伪装成实际值。不得记录 reasoning_content。

语义服务异常建立结构化失败决策，停止知识补查，保守返回可诊断错误。AnswerBudgetLedger 合计硬上限统一为已声明的 200k，具体请求仍受更低配置约束，耗尽包含合计维度。PDF 缓存只驻内存，按路径、mtime、大小和页码校验，有容量上限和失败回退。

回归复现历史三类失败，不访问外部模型。旧配置/请求兼容，Schema 与提示词版本同步；结果质量仍需真实问题验收。
