# 科研关系图 V2

四阶段依次建设持久来源/论断、可恢复抽取、图与原文联合检索、冻结五十篇语料运行。存储为 `knowledge/models.py` 和 `knowledge/store.py`，配置 `configs/knowledge.yaml`，与旧 graph 缓存独立。基础存储和抽取执行器已完成；实时接入与五十篇扩展正在验证，新 change 尚未归档。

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

离线测试覆盖事务发布、来源失效、无来源摘录、并发预算、未知用量、清单修订、租约、断点续跑和正文优先。实际覆盖、用量及最终验收结果将在运行完成后记录。
