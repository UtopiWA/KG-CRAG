# KG-CRAG

KG-CRAG 是供个人使用的科研文献问答工作台，支持自选 PDF 文献库和科研图谱的个性化构建。其问答核心是知识缺口感知纠错 RAG Agent。它判断“找到的材料是否足以回答问题”，按具体缺口选择补查，再生成带原文引用的回答。项目名中的 KG 指 Knowledge Gap；知识图谱是检索工具之一。

当前为迭代 09 正式实验前的个人 Web 工作台。已实现能力、技术取舍及验证状态见[当前版本说明](docs/current_version.md)。

多对象或多属性问题可拆成独立检索任务，保留整体条件，依据具体证据缺口补查；关系图支持按多个起点分组或查找有双方来源的共同对象。配置、边界和人工验收见[多意图检索说明](docs/query_reasoning.md)。

图谱统一实体身份、同源多关系及最多两步关系路径，维护与真实六题结果见[图身份与验证](docs/graph_identity.md)。

普通问答自动选取原文窗口，并提供有来源的原始表格数值供回答模型推导；引用可定位 PDF 原文。回答与历史支持 Markdown 和公式，按问题组织段落。输入框直接选择研究深度和网页搜索，完成核查后逐步显示同一最终答案，上传与构建可在工作台内切页继续。处理流程和配置见[证据质量说明](docs/evidence_quality.md)，用量排障见[研究预算说明](docs/research_budget.md)。

文献库支持全库标题/编号搜索，聊天支持标题与正文搜索及重命名。索引任务可连续排队、取消等待项并在重启后恢复，逐篇校验后自动生效；切换文献不取消后台任务。检索过程按首次查询、补查、结果展示真实渠道及输入，见[过程说明](docs/retrieval_process.md)。PDF 公式与重建边界见[摄取文档](docs/ingestion.md)。

文献与索引可独立删除，旧引用明确失效；队列可停止正在构建的论文并回收候选，显示阶段与批次的估算进度。原稿和完整来源缓存保留。

## 本地启动

在仓库根目录运行：

```powershell
python scripts/start_workbench.py --live
```

先打开 Docker Desktop，再运行上述命令。启动器自动复用或启动默认本地 Qdrant，并等待就绪；不会启动 Neo4j。打开 <http://127.0.0.1:7860>，待侧栏就绪后提问。按 `Ctrl+C` 停止应用，数据库容器保留。自管服务可加 `--no-start-qdrant`，启动较慢可加 `--qdrant-wait 120`。模型与索引配置见[工作台手册](docs/application.md)。

首次使用需要 Python 3.11 或 3.12。需要构建前端时，还需 Node.js 22.12+ 和 npm。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
```

启动脚本自动使用项目的 `.venv`，复用现有构建产物，必要时安装 Node 依赖并生成前端产物。

## 文档入口

先读[当前版本说明](docs/current_version.md)了解整体，再按需要查阅下表。历史运行记录和方案保留原日期，当前科研图以 SQLite V2 实现为准。

| 主题 | 文档 |
|---|---|
| 本地与 Compose 运行、PDF 文献库 | [工作台手册](docs/application.md) |
| 索引构建失败与恢复 | [有限重试、原子写与任务状态](docs/index_build_reliability.md) |
| 索引保留、Docker 与开发缓存 | [存储生命周期](docs/storage_lifecycle.md) |
| 模块、数据与依赖 | [架构索引](docs/architecture.md) · [数据契约](docs/data_schema.md) · [依赖说明](docs/dependencies.md) |
| 论文获取、解析和切分 | [语料获取](data/raw/README.md) · [摄取手册](docs/ingestion.md) |
| 检索基线与旧图适配 | [Dense](docs/dense_rag.md) · [Hybrid](docs/hybrid_retrieval.md) · [早期 Graph 基线](docs/graph_retrieval.md) |
| 科研关系图 V2 | [覆盖与运行](docs/knowledge_graph_v2.md) · [用户增量构建、局部图及报告](docs/user_graph_builds.md) |
| 预审后构建科研图 | [范围、成本估算、样本确认与重新测试](docs/reviewed_graph_construction.md) |
| 图谱预审质量与空样本 | [来源对齐、代表性、原因与批准门禁](docs/graph_preflight_quality.md) |
| 页面地址与图谱清除 | [浏览器历史、记录恢复与清图边界](docs/workbench_navigation.md) |
| 证据纠错、回答和 Web | [纠错工作流](docs/corrective_workflow.md) · [回答与 Web](docs/grounded_answer.md) |
| 评测流程与结果 | [统一评测](docs/evaluation_observability.md) · [实验记录](docs/experiments.md) |
| 公共行为与数据模型 | [OpenSpec 规格](openspec/specs/) · [变更](openspec/changes/) · [Schema 快照](docs/schemas/) · [本批归档记录](docs/spec_archive_2026-12-07.md) |

## 开发检查

在项目虚拟环境安装 `.[dev]` 后，从仓库根目录运行：

```powershell
python -m pip install -e ".[dev]"
pytest -W error
ruff check .
ruff format --check .
mypy
python scripts/export_model_schemas.py --check
npm.cmd --prefix ui test
npm.cmd --prefix ui run build
openspec.cmd validate --all --strict
```

默认测试使用离线替身。原始论文、运行缓存和数据库卷由本地环境维护，凭据配置在本地 `.env`。
