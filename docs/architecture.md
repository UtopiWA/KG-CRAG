# 架构索引

图身份与两跳路径见[身份与验证](graph_identity.md)：`knowledge/identity.py`统一浏览、覆盖及检索投影，`identity_review.py`复用GraphCampaign进行来源绑定的有界维护，SQLite v4新增entity_reviews；`relation_paths.py`执行最多两步的有方向证明。查询规划v8和首次/补查共用graph_path，来源去重保留同Chunk的多个关系绑定，最终打包保留摘录；原始ID、事实及费用不改写。

多意图查询链路见[任务、缺口与图集合检索](query_reasoning.md)：`retrieval/planning.py` 一次生成有原问锚点的任务及渠道表达，`retrieval/tasks.py` 生成需求并公平合并候选；`workflow/nodes/corrective.py` 保留已验证支持、只整理新增来源，`correction/semantic.py` 输出具体缺口；`knowledge/relation_sets.py` 在已发布事实和别名上执行有方向的分组、并集与交集，并返回各侧真实来源。

`retrieval/selection.py` 为原文整理及评估共享选源顺序，保留明确关系的真实证明并按论文轮转；`context_windows.py` 沿已核验摘录选择连续窗口，避免多次裁剪丢掉关系。空补查不重评，最终Critic使用有界12000字符上下文，修正候选仍消费尚未使用的首次核查。

集合目标与检索任务解耦：intersection/union只以用户整体集合目标验收，检索各侧不等于要求分别列穷尽清单。科研关系携带归一节点身份、方向和限定，`graph_relation`由同一来源绑定贯穿评估、生成和核查；连接多篇来源的共同目标优先进入容量窗口，元数据本身不替代原文判断。

工作台导航见[地址与清图](workbench_navigation.md)：ui/navigation.ts投影页面/记录到hash，App.vue在push/replace与浏览器历史恢复之间保持任务归属，LibraryView与GraphBuildView回传记录ID。图谱清除API在空闲保护下复用KnowledgeStore重置，不删文本来源和费用。

最新链路见[可靠性说明](query_reliability.md)与[研究预算](research_budget.md)。`correction/semantic.py` 判断在线语义充分性，`retrieval/context_windows.py` 选择查询子窗口，`models/research.py` 定义请求级研究档位，`providers/usage.py` 汇集实际逐阶段用量。`application/conversation_memory.py` 在 SQLite 持久化滚动摘要，`answering/streaming.py` 解析正文、引用与段落，`ui/scrolling.ts` 管理用户优先的跟随状态。离线规则路径保持兼容。

KG-CRAG 是模块化单体。FastAPI 提供查询、摄取和文献库接口，Vue 通过同源 HTTP 调用。工作流根据结构化状态、证据和预算决策。

```text
PDF → parser → Paper / Chunk → Dense / Sparse 索引与可选 Graph
问题 → facet / 查询规划 → Hybrid + Graph → 自动证据整理 / 原始表格 → 充分性 → 有界纠错 → 回答与校验 → 引用 / Trace
上传 PDF → FIFO 排队并逐篇构建 → 校验同源索引并预备运行时 → 自动启用 → 新请求使用活动快照
冻结题集 + 策略观察 → 统一 runner → 逐题结果 / Trace / 汇总
```

| 能力 | 路径与职责 |
|---|---|
| 工作台 | `ui/` 包含 Vue、检索摘要和独立 PDF.js 阅读页。详细 Trace 由 API 提供。`scripts/start_workbench.py` 在单端口运行本地工作台。 |
| API 与应用 | `src/kg_crag/api/` 提供普通查询、NDJSON 查询流及其他 HTTP 接口。调度和持久化位于 `application/`，包括实时、回放、文献库、会话记忆和追问改写。 |
| 公共契约 | `models/` 定义严格模型，`docs/schemas/` 保存 JSON Schema。 |
| 摄取与索引 | `ingestion/` 获取、解析、清洗和切分论文，`pdf_layout.py` 处理表格与图注；`indexing/` 校验已发布 Chunk，规划和构建索引。工作台支持持久化队列逐篇构建及本地批处理。 |
| 检索与存储 | `retrieval/` 实现 Dense、BM25、融合、重排及图检索；`vector_store/`、`sparse_store/`、`graph_store/` 隔离后端。 |
| 科研图 V2 | `knowledge/` 保存带限定论断、原文窗口、来源版本和调用账本；`campaign.py` 负责有预算抽取与恢复，`retrieval.py` 从实体/原文播种并有界传播，`application.py` 和 `api/knowledge.py` 提供覆盖与活动控制，`ui/KnowledgeView.vue` 浏览关系和来源。配置与运行见 [V2 说明](knowledge_graph_v2.md)。 |
| 证据充分性与 Agent | `correction/` 定义 facet、覆盖、动作和预算；`workflow/` 使用固定状态图及结构化条件边。 |
| 回答、图和外部证据 | `generation/`、`answering/` 管理上下文、回答与引用；`graph/` 管理事实及来源；`web/` 管理受控 Web Evidence。 |
| 模型与配置 | `providers/` 隔离真实模型与替身；`configs/`、`prompts/` 保存版本化配置与模板；`settings.py` 读取本地环境。 |
| 评测与追踪 | `evaluation/` 管理数据门禁、指标、检查点和报告；`observability/` 管理有界 Trace。 |

操作入口见[仓库首页](../README.md)，公共行为见 [OpenSpec 规格](../openspec/specs/)和[进行中变更](../openspec/changes/)。默认测试使用内存后端或替身。

用户图谱构建见[构建与探索](user_graph_builds.md)：`knowledge/builds.py`从活动文本索引冻结增量计划，复用`campaign.py`语义模块，持久化窗口缓存和报告；`configs/knowledge-builds.yaml`规定深度与预算。`knowledge/ranking.py`通过问题/Hybrid原文的稀疏相关性温和调整传播和截取前排序，独立配置`knowledge-ranking.yaml`参与运行图刷新，不改变抽取配方。`GraphCanvas.vue`呈现有界局部图，`GraphRelationCard.vue`共用来源详情，列表由后端过滤分页；对话历史标题位于条目滚动容器外。

`ui/graph-exploration.ts`集中实现展开层的可达性/递归收起、连接布局与坐标保留、相机锚点和标签防碰撞；`GraphCanvas.vue`持有稳定视角及滚轮交互。`KnowledgeView.vue`维护初始图与展开层，预算校验、预览/创建状态和异步版本隔离均在前端完成。

构建报告不再按数量回收；BuildRepository.delete和DELETE /v1/knowledge/builds/{id}只删除graph_builds记录，租约保护运行任务，窗口检查点、事实和费用账本独立保留。历史采用SQLite索引分页，Vue提供单条确认及页码回退；具体边界见[图谱报告](user_graph_builds.md)。

新版[预审构建](reviewed_graph_construction.md)由construction_plan.py组织已索引论文选择、窗口及本地估价，quality.py定义科研Schema与类型边界，construction.py调度模型提出规则、收费样本、反馈修订、批准和正式发布。独立GraphBuildView.vue通过construction API交互，继承已有预算账本与报告。GraphCampaign支持版本化Prompt及冻结上下文，旧v1脚本配方不受新增Prompt文件影响。reset_research_graph.py编排空闲重置，KnowledgeStore负责事务清图和代次保护，live.py在重置后绕过旧图后备。

## 数据与产物

| 路径 | 内容 |
|---|---|
| `data/raw/` | 不可变论文与获取元数据 |
| `data/interim/`、`data/processed/` | 解析、Paper/Chunk、索引清单、检查点和模型缓存 |
| `data/workbench/` | 上传原文、任务、活动与候选快照、本地会话数据库 |
| `data/evaluation/` | 冻结标注与最小 fixture；`results/` 保存本地报告和正式运行锁 |
| `.docker-data/` | 默认数据库卷与日志 |
| `.cache/` | 固定位置的开发检查缓存，可在检查结束后删除 |

`application/library_cleanup.py` 只回收有归属清单的过期工作台索引；`LibraryService` 复用索引变更锁并保护当前、回退、候选及在途问答。`LibraryIndexer` 在构建前登记归属，后台周期与队列间隙处理失败残留。`scripts/cleanup_library_storage.py` 经维护 API 预览/执行同一回收，详见[存储保留](storage_lifecycle.md)。

新增重要入口或变更模块职责时，同步更新此索引。

图谱预审质量见[来源与样本](graph_preflight_quality.md)：`source_matching.py`保留格式等价对齐到原文的跨度，`preflight.py`组织代表性样本、拒收分类和确认质量；`construction_plan.py`拒绝无可用正文的选中范围并估算真实Schema输入。`construction.py`保留窗口诊断、同篇有界回退、跨范围规则上下文和冻结预审设置，API与Vue共用can_approve，未通过时仍展示可读原因。

图实体身份门禁由knowledge/models.py的entity_has_identity统一维护，materialize、KnowledgeStore发布/读取和窗口复用共同执行；覆盖统计使用相同有效事实投影。当前预审Prompt为schema-v4/extract-v5/review-v5/resolve-v2，量值保留限定信息，陈述节点必须有原文上下文。原始事实和账本保留，SQLite按身份投影兼容升级，不合格旧事实在浏览/检索中排除，见[构建质量](reviewed_graph_construction.md)。

文献和索引的移除是两个操作，`index_deleted.json` 只失效引用与维护回退，不隐藏原文。构建 stop_requested 在阶段和向量批次检查，候选回收复用安全 GC 并优先处理取消产物；EmbeddingService 缓存读取在线程中进行。公共 LibraryBuild 兼容增加 progress_percent、stop_requested 和 delete_index 操作，Vue 使用确定值进度和失效引用标记，详见[管理说明](application.md#pdf-文献库与构建)。

`application/search.py` 为文献与聊天提供字面搜索归一化。文献目录先过滤标题/编号再分页，聊天通过参数化 SQLite 查询标题、提问与回答正文，并独立返回全局运行会话。`ConversationStore` 兼容迁移 title_customized，PATCH 重命名不改变历史或被首轮自动标题覆盖。Vue 在上传同行与新对话上方提供搜索，以及行内标题编辑。

回答正文由 `answering/context.py` 保留 Markdown 换行并按表达块附引用，`grounded-answer-v12.txt` 允许按问题组织表达并约束对象身份和完整公式边界。`ui/AnswerText.vue` 和 `ui/markdown.ts` 共用安全 Markdown/KaTeX 与引用 token 渲染；来源、语义充分性和最终 Critic 仍分属独立边界，详见[回答说明](grounded_answer.md)。

`semantic-support-v8.txt` 在既有评估中判断完整对象身份和公式完整性，别名须由短原文支持；程序核验 ID、摘录及 direct/alias 结论。`workflow/answer.py` 区分 Web 候选、有效支持及评估失败，无有效支持不生成。`application/services.py` 从独立 Web Trace 投影补查动作、查询与覆盖数量，失败分类只输出安全标识；新增字段兼容旧会话。

最终缺口由 `answering/checker.py` 的阻断性发现与有效覆盖共同计算，决策和结果共享规则，不能被旧 Web 覆盖清除。`answering/critic.py` 按 BoundEvidence 为每个引用分配原文窗口，容量不足明确核查失败；默认 `answer-critic-v9.txt`。应用以 validation_codes 和要点原因解释最终核查，保留早期搜索成功的事实。

`application/local_startup.py` 为本机启动提供默认 Qdrant 复用、Compose 启动及有界就绪等待，`scripts/start_workbench.py` 仅编排。远程/自定义服务与离线模式不自动管理 Docker，原有卷保留，不自动启动 Neo4j。

文献删除复用后台 jobs，`operation=delete`。`LibraryIndexer.remove` 按剩余 processed 版本生成同源 Dense/Sparse 快照（可为空），`LibraryService` 自动启用并记录 deleted.json；当前图来源随快照更新。删除标记阻止原文及定位读取、旧快照恢复，原稿和缓存不擦除。普通 UI 只有单篇删除，整体回退保留维护 API。

`LibraryService._catalog_overview` 合并列表/详情并发目录读取，短期缓存由上传、任务和活动索引变化失效；冷读使用 scandir 和按文件版本缓存的配置，并在启动时预热目录。API 列表返回 offset/limit 切片及 Server-Timing。回答生成仍由真实 Schema 约束，但工作台只交付最终核查结果，`ui/presentation.ts` 在客户端渐进展示同一最终文本，错误仅记录字段路径。快照回退是整体索引切换，与单篇文件删除不同。

查询规划位于 `retrieval/planning.py`，供首次实时检索、内部补查和 Web 共用。`retrieval/diagnostics.py` 在工具调用处记录实际查询并分段写入 Trace，`application/retrieval_process.py` 投影兼容的 `retrieval_steps`，Vue 按首次查询、补查、结果显示。长度与来源边界见[检索过程](retrieval_process.md)。

`LibraryService` 复用持久 jobs 管理有界 FIFO 自动构建队列，单 worker 出队时绑定最新基准，失败继续、等待可取消，重启只恢复尚未开始的自动项。目录投影当前任务与全局队列，页面允许连续提交；维护操作保持互斥。

证据质量链路见 [上下文、图谱与表格](evidence_quality.md)。`application/research.py` 在初检和内部补查后提供原文窗口与有界缓存的原表数值，深入档可由模型选择已知来源 ID。`application/tables.py` 提供后台原表读取和完整连续 PDF 文本定位，`answering/packing.py` 装配回答上下文。V2图按活动索引版本和Chunk哈希核对来源，用实体与Hybrid原文共同播种后返回真实Chunk Evidence；无有效新事实时保留旧图后备。整篇事实发布改变图修订号，调用记账不会触发查询快照重建。文献详情只提供 PDF 阅读，阅读器按摘录高亮文本或原表区域。

工作台的运行槽与会话浏览选择独立；SQLite 会话准入保持全局单任务。`ui/conversation.ts` 处理提问时间分组；会话列表返回运行标记。引用短预览与完整定位文本分离，`POST /v1/library/documents/by-id/locate` 接收长定位文本。在线要点由原问片段组成，查询与补查反馈由 `retrieval/planning.py` 管理。


construction/options通过KnowledgeStore.covered_papers判断当前有效发布覆盖，Vue可快捷勾选未入图。construction_plan分离典型阶段估价和原保守预算；前台只在正式构建前展示manifest中的固定预估。remaining_cost仅按冻结单价扣除完成工作供后台准入，不做样本校准；实际usage由provider写入调用账本，Vue进度只显示结算量，未知时显示至少已使用的下界，普通界面隐藏预留。详见[增量选择与成本](graph_preflight_quality.md#增量选文与成本显示)。


cost_history.py只读现有完成账本，将多次试抽及自动重试按阶段实际工作量归一，每个构建每阶段均权取有界中位数；construction_plan保留原始阶段/单价和费用口径，冷启动或阶段缺历史回退结构公式，安全预算不打折。GraphConstruction只在plan读取历史，保存后不重估；v2/v3记录只读近似兼容，不迁移calls或放松语义缓存。详见[阶段成本校准](graph_preflight_quality.md#按阶段工作量校准)。


[索引故障恢复](index_build_reliability.md)：file_io.py为原稿元数据、索引清单/检查点及任务提供唯一暂存、原子替换与短暂文件占用恢复。QdrantVectorStore解包SDK网络错误，仅对幂等调用有限重试；SparseIndexPipeline把同步和检查点归入单一逐篇结果。LibraryService合并任务进度/候选/停止并保护终态，LibraryIndexer保留索引层安全诊断，不让失败候选替换活动索引。

Schema-v4将类型/定义的模型选择与quality.compile_contract的静态连接角色推导分开，GraphCampaign按版本分派解析器，旧版不迁移；construction.py识别规则生成阶段失败。construction_sources按标题casefold与ID排序，展示次序不进入冻结计划身份。根因及恢复边界见[规则预审](graph_preflight_quality.md#规则生成阶段失败与新版编译)。
