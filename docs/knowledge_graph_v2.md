# 科研关系图 V2

四阶段依次建设持久来源/论断、可恢复抽取、图与原文联合检索、冻结五十篇语料运行。存储为 `knowledge/models.py` 和 `knowledge/store.py`，配置 `configs/knowledge.yaml`，与旧 graph 缓存独立。原50篇研究活动完成580窗和1,566条有效正文关系；相关change已在2026-12-05同步主规格并归档。[运行记录](research_graph_run_2026-11-29.md)包含该活动的实际用量、磁盘、失败和验收边界，不代表以后调整后的活动索引数量。

论断包含主体、关系、客体、原文摘录、条件、来源窗口、Chunk 哈希、处理版本及生产模型。窗口来自既有 Chunk，不改变检索索引身份。发布整篇事实使用 SQLite 事务，源版本不匹配或已退出活动语料的论文在读图时过滤；问答模型不参与已发布事实的查找键。`materialize` 拒绝原文之外的摘录和实体，语义复核在后续抽取阶段进行，程序来源校验不等于语义正确。

任务账本调用前使用 `BEGIN IMMEDIATE` 原子预留预算，成功后用实际输入/输出核算；未知用量及重启时尚未结算的调用保留完整预留，不能视为免费。停止状态与完成结果都持久化，后续活动执行器据此恢复。累计上限200万 Token，默认目标180万；正文、归一、复核、概况及验收都要计入同一冻结活动。

五篇试点发现信息密度排序偏向附录，以及长事实编号导致概况/归一输出截断。已改正文各节优先、局部短编号和归一分批。核心最多18窗、普通最多10窗，共最多580窗；不足配额不重复填充。试点、失败、修订费用保留；`campaign_revisions` 保存修订前后清单，旧任务生产版本不被覆盖。结果/比较/局限论断必须模型复核，其余15%窗口抽样。实体增加实验、结果、局限及特征，确定的论文、作者和包含关系直接从元数据生成。

在仓库根目录、激活虚拟环境后运行：

```powershell
python scripts/run_graph_campaign.py                        # 本地计划
python scripts/run_graph_campaign.py --prepare              # 仅本地解析
python scripts/run_graph_campaign.py --status               # 用量及进度
python scripts/run_graph_campaign.py --run --online --confirm-budget --batches 40
python scripts/run_graph_campaign.py --stop
python scripts/run_graph_campaign.py --resume --run --online --confirm-budget --batches 40
```

每批最多50次调用、失败重试最多2次、超时90秒。跨进程租约禁止同活动并行；停止等待当前调用结算后保存检查点，重启不重复完成项。来源或配置变化暂停；显式 `--revise-plan` 留下审计后修订清单，不能重置预算。使用现有 `.env` 模型，凭据不进入清单或响应。

冻结语料位于 `configs/research-corpus.json`：20篇RAG、15篇Agent、10篇评测、5篇综述。44篇已有本地文件，补充6篇来自arXiv；原PDF均验证签名、大小和SHA-256。`prepare_research_corpus.py` 默认只验证，`--acquire` 有界补齐缺失（最多6篇），`--activate` 需要停止工作台后一次构建并发布50篇文本索引。原稿保留，移出索引的旧引用失效。本地解析和Embedding不消耗LLM Token。

离线测试覆盖事务发布、来源失效、无来源摘录、并发预算、未知用量、清单修订、租约、断点续跑和正文优先。含试点、失败及问答验收累计核算1,825,926 Token，未超过200万硬上限；这些问答是功能验收，不是正式准确率评测。

工作台现通过[独立预审页面](reviewed_graph_construction.md)选择已索引论文和抽取范围、本地估价、付费生成样本并人工确认后建图，200万后台上限。关系继续使用局部图和分页列表。普通文本索引不会自动发起付费抽取；上面的脚本仅用于旧冻结活动，清图后不能恢复该旧活动。

启用图检索仍使用现有 `KG_CRAG_LIVE_ENABLE_GRAPH=true`。有效V2事实优先，旧元数据图为无新事实时的后备。实体别名和Hybrid召回Chunk共同播种，带置信/复核权重的有界个性化PageRank回到真实Chunk；路径只帮助找来源，不替代现有LLM语义充分性与回答核查。活动论文移出文本索引或来源版本/哈希不匹配后不再返回图证据。图节点、跳数、候选、PPR次数和最终Evidence数量均有上限。

API保留`overview`、`relations`及旧活动控制，新增`neighborhood`、`build-options`、`POST builds/preview`、`POST builds`和构建历史/详情/恢复。`relations`支持offset及关系类型过滤，兼容旧limit（最多50），页面固定每页10条。响应不包含路径或凭据；浏览和预览不调用模型。

图查询权重位于 `query_weights`，不参与抽取生产配方；调整图检索权重不必重抽事实。V2装配后单次图查询为空会交给Hybrid补足，避免旧图绕过实体边界。引用页码来自支持摘录所在Chunk，跨页窗口不统一指向第一页。

论文与作者元数据参与窗口联通，Hybrid命中未抽图片段也可从所属论文播种；它们仍只用于发现原文。专名匹配支持“介绍GAIA”这样的中文句子，保留拉丁名称的连字符边界；`query_stop_words` 防止通用问句词替代实际主题。旧缓存中的空作者ID字符串会还原缺失值，再按论文与姓名分别标识，避免不同作者错误合并。

`audit_research_graph.py` 默认离线核对全部选中事实，`--repair` 在活动租约下逐篇剔除无效来源/自环，补齐元数据和引用页码，规范化旧别名映射并保留决策审计；不消耗模型Token。审计使用完整候选规模，不能把查询Top-K截断误判为事实无效。

研究语料维护脚本将CPU Embedding批次设为4、单次整库候选期限为3600秒；超时保留已完成点与内容寻址缓存，再运行相同命令可以续建。普通工作台单篇构建期限保持原设置。Windows系统分页文件单独核算，不计入图谱数据库空间。

维护进程默认 `OMP_NUM_THREADS=8`、`MKL_NUM_THREADS=8`，调用者已经设置的值优先。线程设置在模型加载前生效，只影响本地性能和峰值资源，不改变模型、文本及向量缓存身份。
