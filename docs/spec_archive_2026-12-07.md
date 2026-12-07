# 2026-12-07 已完成变更同步与归档

本次按用户明确授权归档8个任务已全部完成的change，使用`openspec archive <name> --yes`同步主规格后移动到同日archive目录，未跳过规格同步或校验。代码与运行数据不变。

| Change | 已同步能力 |
| --- | --- |
| [strengthen-graph-extraction-contract](../openspec/changes/archive/2026-12-07-strengthen-graph-extraction-contract/proposal.md) | 科研抽取契约、陈述型实体身份 |
| [add-reviewed-graph-construction](../openspec/changes/archive/2026-12-07-add-reviewed-graph-construction/proposal.md) | 可配置范围、预审/确认、模型响应与反馈输入 |
| [improve-graph-preflight-quality](../openspec/changes/archive/2026-12-07-improve-graph-preflight-quality/proposal.md) | 连续来源格式对齐、代表样本与批准门禁 |
| [stabilize-graph-schema-preflight](../openspec/changes/archive/2026-12-07-stabilize-graph-schema-preflight/proposal.md) | Schema-v4静态角色派生、选文标题排序 |
| [improve-graph-selection-and-cost-estimates](../openspec/changes/archive/2026-12-07-improve-graph-selection-and-cost-estimates/proposal.md) | 固定预估、真实用量、阶段工作量校准 |
| [manage-graph-build-history](../openspec/changes/archive/2026-12-07-manage-graph-build-history/proposal.md) | 不限量分页历史、单条删除、十条可见布局 |
| [add-workbench-history-and-graph-clear](../openspec/changes/archive/2026-12-07-add-workbench-history-and-graph-clear/proposal.md) | 工作台URL/浏览器历史、显式清图 |
| [harden-library-index-builds](../openspec/changes/archive/2026-12-07-harden-library-index-builds/proposal.md) | 索引依赖有限重试、原子写、检查点与进度保护 |

同步主规格为user-graph-builds、provenance-aware-knowledge-graph、query-application和pdf-library-workflow。合并时消除了普通构建三档/自选预算旧表述，以及旧Schema要求模型枚举全部角色与新版静态推导的冲突；兼容维护接口仍保留，不改变实现。

## 保留的进行中变更

- add-durable-conversation-memory：真实模型长会话追问尚未完成验收。
- establish-evaluation-and-observability：正式冻结测试运行及最终联合验收未完成。

前一轮提出的多意图检索任务、局部证据积累、缺口驱动补查和图集合语义仍为待审阅方案，未因本次归档宣称已实现。

## 验证边界

原实现的验收记录保留在各归档tasks及对应运行文档。本次为规格与文档整理，只运行OpenSpec严格校验、归档覆盖与差异/链接检查，不把历史pytest、类型或浏览器结果当成本次重跑。未执行真实模型、网页、图谱重抽、索引重建或正式评测；历史明确未验证的在线质量/环境限制继续保留。原提案的中文章节格式可能触发非阻断性提示，未为归档重写历史提案。

本次实际校验：`openspec validate --all --strict`共14项通过；8个归档目录均存在且任务全完成，20条变更需求均可在主规格找到；本批更新的文档链接检查0处失效，Git差异检查通过。未重跑pytest、Ruff/mypy或浏览器，本次无代码变更。
