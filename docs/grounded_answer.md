# 回答反思与受控 Web 兜底

回答阶段只消费已经终止的纠错工作流结果。内部证据充分时生成带 Claim、Citation 和 facet 绑定的回答；内部知识确实缺失时，才允许在显式开关、可信域名和独立预算都满足的情况下调用一次 Web。所有来源最终统一为 `Evidence`，外部证据始终标记 `external=true`。

## 默认边界

- `grounded_answer.enabled` 与 `grounded_answer.web.enabled` 默认关闭；请求侧还需显式允许 Web。
- 单题最多生成 2 次、Critic 1 次、反思 1 次、Web 1 次，本阶段 LLM 合计最多 3 次。
- 仓库运行配置允许输入 160,000、输出 16,000 Token，证据上下文最多 48,000 字符、16 条、每条 8,000 字符。完整 Prompt 硬上限 64,000 字符，累计上下文预算 128,000 字符。上限不是固定消耗，模型自身仍需支持实际输入。
- Web 最多返回 5 条，单条摘录最多 2,000 字符，外部上下文合计最多 8,000 字符。
- 内部重新检索复用纠错工作流的原预算，总检索轮次仍不得超过 2；二次检索仍不足时直接保守停止，不再浪费回答生成调用。
- 回答阶段使用 `grounded_answer.budget` 作为共享账本。先计算问题和指令占用，再装入证据；实时请求全部启用 adaptive_budget，按完整提示长度和剩余额度保守预留，同时预留 Provider 单次输出上限。首轮、重写和语义核查共用预算。兼容旧离线对象时保留 8,800/3,200 Token 默认值及原预留方式。实时三档进一步收紧上下文，总硬限 200,000 Token，详见[研究预算](research_budget.md)。
- 首轮或重写无法预留预算时，跳过此次生成。Trace 的 `answer_generation_skipped` 记录 `budget_dimensions`，用于区分上下文长度、Token 和调用次数。正文只保留已验证的结论、引用及简短证据边界，详细诊断由结构化结果提供。
- 当内部纠错以知识缺失、无正向收益或内部预算耗尽结束且仍有缺失 facet 时，已获请求许可的可用 Web 优先于回答阶段的重复内部补检；若 Critic 发现“内部充分”结果实际存在不支持、来源或 facet 错配，也可把受影响 facet 恢复为缺口并触发 Web。检查通过的内部充分结果、执行失败或输入非法时不触发 Web。
- Tavily 请求会使用与客户端复核相同的可信学术域名白名单进行服务端 `restrict` 过滤，查询优先放置目标实体和 facet 中的证据词，并请求每个结果的有界纯文本正文。当普通搜索摘要只有页面元数据时，转换器从目标实体附近截取正文并保留相关搜索片段；单条 2,000 字符和总计 8,000 字符的上限保持不变。返回后仍再次校验最终 URL 和来源类型。
- 同论文上下文只帮助补充候选，不会仅凭论文范围直接证明 facet。实时语义评估按已输入来源判断支持；离线规则门禁仍识别缩写、驼峰名和项目名。08F 普通单主题问题不额外调用 facet 模型，复杂比较、多跳或深入档才按配置分解；模型候选须绑定原问逐字片段，查询规划负责不同检索通道的中性表达。Web 来源仍需接受结构、引用和语义检查。若同一 Web 轮次已有 arXiv、论文站或学术数据库覆盖 facet，GitHub 等项目页不再获得该 facet 绑定，未绑定的外部结果也不会进入回答上下文。

运行参数位于 `configs/default.yaml` 的 `grounded_answer` 节。真实模型和搜索密钥只通过 `.env` 或进程环境传入；Tavily 还需设置 `KG_CRAG_WEB_SEARCH_PROVIDER=tavily`、`KG_CRAG_WEB_SEARCH_API_KEY` 和 `KG_CRAG_ENABLE_WEB_FALLBACK=true`。`glm-5.3-flash` 不能关闭思考，建议设置 `KG_CRAG_LLM_REASONING_EFFORT=low`；否则大量 `reasoning_content` 可能在结构化正文生成前耗尽输出额度。

回答前的原文窗口和原始表格准备使用 `corrective_workflow.research`，由请求级 depths 进一步约束，见[证据质量说明](evidence_quality.md)。快速与标准不调用模型抄录，深入可选已知来源 ID；程序不执行表格计算。逐阶段 Provider 实际用量优先汇总，缺失时明确估算。正文图的离线批量抽取预算保持原值。

仓库运行模板为 `prompts/grounded-answer-v7.txt` 和 `prompts/answer-critic-v4.txt`。生成按问题组织证据和结论，回答模型可据原表数值推导，保留指标、层级、比较方向和单位；推导不得冒充原文报告值或程序验证。语义检查在启用时补充核查主体和范围。工作台先完成全部核查，再按最终答案逐步显示正文和完整引用，等待期间只显示阶段。复现旧实验时，按冻结配置指定对应版本的 Prompt。

## 检查与失败语义

检索覆盖和回答终止是不同阶段的结果。证据足够时，首次 JSON、Schema 或引用结构失败可在剩余预算内使用同一批证据重试一次。两次生成用量共用原限额。同一证据上的重写失败时，保守结果可保留首稿中仍能单独核实的结论和原引用。无法定位的语义错误会阻止保留首稿。最终停止原因和脱敏 Trace 仍记录生成失败。

候选回答先经过确定性结构、引用、来源、facet、数值和冲突检查。把“暂无可信结论”“证据不足”“Evidence 未包含所需信息”等拒答绑定到已覆盖 facet 时，确定性检查会产生 `abstention`，不会再把格式正确的拒答当作事实答案；内部或外部 Evidence 覆盖也不能代替回答实际形成带引用的事实 claim。只有确定性检查通过时才调用一次语义 Critic；其有界上下文优先保留候选实际引用的 Evidence 及原 E 编号，不会让未引用的前序搜索结果挤掉待检查来源。检查失败后只能选择一次重新生成、内部重新检索或 Web 补证；若内部纠错已经判定无正向收益，或 Critic 已证明现有来源不支持结论，则把这一次补救机会交给已获许可的 Web，而不重复相同内部证据。拒答重写只能使用同一个有界回答上下文，可拆分复合结论或补出首稿遗漏的已支持 facet；未知引用、未知 facet 和逐结论 Evidence—facet 支持仍是硬门禁，但不再比较首稿与重写稿的绑定集合，不确定性边界也无需伪造引用。Web 或补检完成后的首次回答若错误拒答，也可消费剩余的第二次生成预算完成同范围重写，但不会再次搜索或检索。补救完成后只能接受或保守停止，不会进入第二轮反思；首轮已使用 Critic 时，Web 后只执行确定性检查，避免突破单次 Critic 和三次阶段 LLM 调用上限。

系统关闭 OpenAI SDK 的隐式重试，也不会切换服务。Provider 超时立即停止；429、5xx、连接故障或空响应等明确标记为 retryable 的快速故障，在剩余预算允许时最多显式重试一次。Web 或补检完成后的首次输出若仅因 JSON、Schema、引用或 facet 绑定结构非法，可使用剩余生成预算重写一次，但不重复搜索或检索。`finish_reason=length` 且正文为空属于确定的额度耗尽，不重复提交相同请求。两次调用均计入预算和 Trace，Trace 只记录安全的 retryable、HTTP 状态码、异常类型、结束原因和推理字符数，不记录推理正文。回答与 Critic 解析只额外容忍包裹单个对象的 Markdown JSON 围栏，Schema、引用和 facet 绑定仍严格校验；失败按 Provider 请求、JSON、Schema、未知 ID 和绑定错误分类，且不保存原始响应。最终结果会保留终止时的 facet 评估、冲突、内部动作、缺失 facet、内外证据、停止原因、预算和脱敏 Trace，从而明确知识边界。

OpenAI-compatible Provider 返回合法 usage 时按逐请求实际 Token 结算；无 usage、请求失败或实际值超过既有预留边界时采用保守估算。应用响应通过 `token_usage_source` 区分 `actual`、`estimated`、`mixed` 和 `none`。

## 恢复与产物

检查点和最终报告使用输入、配置、Prompt、模型与 Provider 版本组成的内容身份，并原子写入配置的工作区相对路径。身份一致且最终结果存在时直接复用。恢复只继续能够证明已经完成的纯计算阶段；若检查点位于可能已经发起外部调用的边界，则保守终止，避免重复消费调用额度。

运行产物和评测结果位于 `data/processed/`，属于可再生内容，不提交 Git。公共结果与评测报告 Schema 位于 `docs/schemas/`。

## 评测命令

```bash
# 只校验 12 题冻结集、录制 Web fixture 和最坏预算，不访问网络
python scripts/evaluate_grounded_answer.py --dry-run

# 默认离线录制评测；结果按身份缓存
python scripts/evaluate_grounded_answer.py

# 真实 Provider 验收必须同时确认，且显式限制为 5～10 题
python scripts/evaluate_grounded_answer.py --online --confirm --limit 5
```

默认测试全部使用 Mock 或录制响应。真实验收测试只有设置 `KG_CRAG_RUN_GROUNDED_ONLINE=1` 后才会运行，并且仍受 CLI 双重门禁和严格超时限制。
