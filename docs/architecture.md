# 架构与源码导航

KG-CRAG 是模块化单体：Vue 工作台负责交互，FastAPI 后端负责会话、文献、图谱及问答编排，检索器和模型通过适配接口接入。项目名中的 KG 指 Knowledge Gap（知识缺口）；知识图谱是补充证据的工具之一。

当前能力和交付边界见[版本说明](current_version.md)，运行命令见[工作台手册](application.md)。本文解释模块之间如何协作，不记录历次修复流水。

## 三条主链路

```text
PDF → 解析/清洗/切片 → Paper、Chunk、质量报告
                         ├→ 本地向量模型 → Qdrant Dense
                         ├→ SQLite FTS5 Sparse
                         └→ 用户预审抽取 → SQLite 科研论断图

问题 + 会话ID → 历史消解 → 查询任务/渠道规划 → Hybrid + Graph
 → 原文窗口与表格数值 → 语义充分性 → 按缺口补查
 → 回答生成 → 结构/引用检查 → 语义核查 → 最终答案、引用和检索过程

选定已索引论文 → 本地成本估算 → 模型拟定规则与试抽取
 → 用户调整/批准 → 正式抽取、复核、归一 → 逐篇事务发布 → 构建报告
```

Dense、Sparse、Graph、Web 的命中统一转换为 `Evidence`。下游判断证据是否满足问题，不直接依赖数据库专有返回格式。Web 只在内部证据不足且配置和请求均允许时进入链路。

## 模块职责

下表中的包路径均位于 `src/kg_crag/`。

| 模块 | 职责与关键入口 | 说明 |
|---|---|---|
| `api/` | `create_app`、查询/文献/会话/图谱路由、NDJSON 事件 | [工作台](application.md) |
| `application/` | `live.py` 装配运行时；`services.py` 投影响应；`conversations.py` 编排追问；`conversation_store.py`、`conversation_memory.py` 保存历史和摘要 | [可靠性](query_reliability.md) |
| `application/library.py`、`library_index.py` | 上传目录、FIFO 索引队列、停止、删除、自动发布和活动快照 | [索引恢复](index_build_reliability.md) |
| `application/library_cleanup.py` | 根据归属清单和保护集合回收工作台候选与过期索引 | [存储生命周期](storage_lifecycle.md) |
| `ingestion/`、`indexing/` | 解析版面、表格/图注、稳定切片、质量门禁、索引计划和检查点 | [摄取](ingestion.md) |
| `retrieval/` | Dense/Sparse、RRF 融合、重排、任务合并、原文窗口、实际查询诊断 | [Hybrid](hybrid_retrieval.md)、[查询推理](query_reasoning.md) |
| `vector_store/`、`sparse_store/` | Qdrant 与 SQLite FTS5 访问接口；离线内存替身 | [Dense](dense_rag.md) |
| `knowledge/` | 科研图持久化、抽取活动、身份投影、图传播、集合关系及两步路径 | 见下一节 |
| `correction/`、`workflow/corrective.py` | facet、语义充分性、动作效用、预算和固定 LangGraph 状态图 | [纠错](corrective_workflow.md) |
| `generation/`、`answering/`、`workflow/answer.py` | 证据装配、Claim/Citation、确定性检查、Critic、一次受限补救 | [回答与 Web](grounded_answer.md) |
| `providers/`、`web/` | OpenAI 兼容模型、真实用量、搜索提供方和可信来源策略 | [预算](research_budget.md) |
| `models/`、`settings.py` | 严格公共契约、环境配置；Schema 快照在 `docs/schemas/` | [数据模型](data_schema.md) |
| `evaluation/`、`observability/` | 冻结数据、三策略观察、检查点、逐题报告、脱敏 Trace | [评测](evaluation_observability.md) |

`graph/` 和 `graph_store/` 保留早期元数据图及 Memory/Neo4j 适配，用于基线和兼容验证。当前科研图的实时路径以 `knowledge/` 的 SQLite 存储为准，不要求启动 Neo4j。

## 科研图内部边界

| 组件 | 负责的事情 |
|---|---|
| `construction_plan.py`、`cost_history.py` | 冻结已索引来源、选择窗口、按阶段估算成本；历史只校准阶段单价，保存后不边运行边改预估 |
| `construction.py`、`preflight.py`、`quality.py` | 模型规则草案、代表样本、反馈修订、批准门禁，以及固定类型的连接角色约束 |
| `campaign.py`、`store.py` | 调用预留/结算、持久任务、租约、断点续作；整篇事实与窗口事务发布 |
| `identity.py`、`identity_review.py` | 基于来源的共享实体身份视图；保留原始 ID、事实和审核依据 |
| `retrieval.py`、`ranking.py` | 问题实体与 Hybrid 原文共同播种，有界 PPR 传播及相关性排序 |
| `relation_sets.py`、`relation_paths.py` | 有方向的分组/并集/交集、最多两步关系证明；返回每一侧或每一步的原文来源 |

图浏览、覆盖统计和查询使用同一个有效身份投影。图连通只说明候选关系存在，最终还要核验论文归属、用途、版本和问题限定。[图身份与实测](graph_identity.md)说明了这个边界。

## 前端与任务生命周期

`ui/App.vue` 组织问答、文献库、科研图和图谱构建页面，`navigation.ts` 使用 hash 路由同步浏览器前进/后退。`KnowledgeView.vue`、`GraphCanvas.vue` 和 `graph-exploration.ts` 管理局部图、邻居展开/递归收起、相机及滚轮缩放；关系列表固定每页 10 条。

`AnswerText.vue`、`markdown.ts` 共用安全 Markdown/KaTeX 渲染。`presentation.ts` 在收到核查通过的最终结果后渐进显示同一文本；当前工作台不展示会被重写的模型草稿。`scrolling.ts` 在用户向上阅读时暂停跟随。

问答的运行槽独立于当前浏览会话，切换页面或会话继续生成，SQLite 限制全局同时一轮问答。刷新或关闭页面会取消请求，没有独立于浏览器连接的后台问答任务。索引和图谱构建则有各自持久任务与恢复机制，不能混同。

## 存储与一致性

| 数据 | 当前载体 | 发布/恢复边界 |
|---|---|---|
| 原始 PDF、获取信息 | `data/raw/`；上传稿在 `data/workbench/` | 原稿保留，删除标记控制产品可用性 |
| Paper/Chunk、质量报告、索引清单 | `data/processed/` 及工作台快照目录 | 内容/版本身份、原子文件替换、质量门禁 |
| Dense | Qdrant | 与活动 Chunk 清单和模型身份绑定 |
| Sparse | SQLite FTS5 | 与 Dense 同源；新快照通过校验后自动启用 |
| 会话、轮次、摘要 | 本地 SQLite | 会话隔离、运行准入、删除级联；重启保留历史 |
| 科研论断、身份审核、构建与调用账本 | 科研图 SQLite | 当前 schema v4；逐篇事务替换，费用独立保存 |
| 队列、活动指针和回收归属 | 工作台 JSON/清单 | 原子写；重启恢复等待项，处理中项显示中断 |
| 模型缓存、数据库卷、运行报告 | `data/interim/`、`data/processed/`、`.docker-data/` 等 | 本地运行资产，不提交 Git |
| 开发检查缓存 | `.cache/` | 与运行资产分开，可清理 |

文献列表由后端目录服务过滤、排序、分页，并有短期元数据缓存；不是把全部文献发给浏览器分页，也不是 SQL 文献表查询。聊天和图谱构建报告使用 SQLite 查询与分页。文献/索引删除后，旧会话仍保留，引用访问时按当前有效状态提示失效。

## 配置与规格

`configs/default.yaml`、`retrieval.yaml`、`knowledge*.yaml` 和 `prompts/` 保存版本化参数与提示词；本地 `.env` 提供凭据和功能开关。`scripts/start_workbench.py` 编排虚拟环境、前端与默认本地 Qdrant，具体启动逻辑复用 `application/local_startup.py`。

公共行为见 [OpenSpec 主规格](../openspec/specs/)及[进行中变更](../openspec/changes/)。代码已实现但未归档的变更见[当前版本状态](current_version.md#规格与验证状态)。历史设计和运行记录保留原日期，不作为实时覆盖统计。
