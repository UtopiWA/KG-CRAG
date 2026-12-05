# 图谱测试文献范围调整

用户授权将文献库缩到80篇、文本索引缩到30篇。维护前实际为116篇、50篇已索引；维护后已核对80/30。删除36篇未索引文献，另从活动索引移出20篇。保留原始PDF、来源缓存、旧图事实与费用账本，文献删除沿用工作台逻辑标记；移出索引的来源不再参与实时图，旧引用失效。本操作不清理磁盘原稿。

最终复核实时图覆盖30篇、包含1,094条已有正文关系；逐项检查20个移出索引及36个删除文献的引用均返回410。它们的旧事实仍保存在持久库中，不参与当前查询；本轮没有重抽取或修复这些事实。

30篇按原研究语料类别保留12篇RAG、9篇Agent、6篇评测、3篇综述；原50篇全部保留在文献库，另保留30篇偏通用检索/Agent的候选，减少医学、行业应用等偏题材料。未改历史research-corpus.json的冻结50篇实验清单；这份30篇范围用于交互测试，不作为正式评测划分。

| 类别 | 已索引论文 |
|---|---|
| RAG（12） | RAG、GraphRAG、HippoRAG、HippoRAG 2、LightRAG、KGGen、Active Retrieval、Self-RAG、PaperQA、CRAG、RAPTOR、Adaptive-RAG |
| Agent（9） | CAMEL、MetaGPT、ReAct、Toolformer、Reflexion、Generative Agents、AutoGen、SWE-agent、Voyager |
| 评测（6） | AgentBench、GAIA、WebArena、ToolLLM、SWE-bench、τ-bench |
| 综述（3） | The Rise and Potential of LLM Based Agents、RAG for LLMs: A Survey、Graph RAG: A Survey |

完整Paper ID、保留/移出清单及候选快照身份保存在本地data/workbench/corpus-selection.json，不提交PDF或运行数据库。维护复用LibraryService.replace_research_corpus，一次生成30篇Dense/Sparse同源候选并校验发布，避免逐篇删除产生20个整库快照；重新使用本地Embedding缓存，无LLM调用。原50篇图谱生产报告仍是历史事实，不能把它当作当前实时覆盖数量。

测试更新图谱时，已有来源可能直接复用，所以标准档无新增工作是正常结果。若要测试实际模型构建，可选更深档，或从保留的未索引候选中添加一篇再预览。不要为了产生进度条而删除全库检查点；需要无缓存试验时应使用单独的临时数据库。
