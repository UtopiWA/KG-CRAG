# 工作台运行手册

Vue 工作台通过公共 FastAPI 接口提供问答、证据诊断和 PDF 文献库。首次运行先按[仓库首页](../README.md)安装依赖。

## 启动与关闭

从仓库根目录运行 `python scripts/start_workbench.py`，访问 <http://127.0.0.1:7860>。脚本使用项目的 `.venv`，复用或构建 `ui/dist`，在同一回环端口提供 Vue 和 API。按 `Ctrl+C` 关闭，端口冲突时可加 `--port 7862`。

默认启动时，侧栏的三个案例可以直接运行。固定回放供离线演示和测试，使用预设数据观察检索决策。示例引用没有对应 PDF。输入框始终用于实时问答。

| 回放案例 | 演示的决策 |
|---|---|
| 证据充分，直接回答 | 首次检索的证据覆盖方法定义和核心做法，系统直接回答。 |
| 发现缺口，补查后回答 | 首次检索只找到方法 A，用关键词补查方法 B 后再回答。 |
| 证据不足，停止推断 | 内部缺少实验结果，外部来源不可用，系统暂不下结论。 |

「查看证据与检索过程」展示检索来源、证据缺口、补查结果和结束原因。实时结果还显示简明用量。在输入框左下方打开「问答设置」，可控制实时请求是否允许补查外部网页。实时失败会给出提示，回放由用户从侧栏单独触发。

开发前端时，可在两个终端分别运行 `kg-crag-api`（项目虚拟环境）和 `npm --prefix ui run dev`。在 Windows PowerShell 下可使用 `npm.cmd` 启动。Vite 默认转发到 `http://127.0.0.1:8000`，可在 Vite 终端设置 `KG_CRAG_UI_API_BASE_URL`。

### 实时问答与构建

1. 准备 Qdrant。本机 Docker 可运行 `docker compose --profile stores up -d qdrant`，已有服务可用 `KG_CRAG_QDRANT_URL` 配置。
2. 用 `python scripts/prepare_demo_models.py` 查看固定模型计划，加 `--confirm-download` 准备模型，或加 `--local-files-only` 验证已有缓存。缓存根为 `KG_CRAG_MODEL_CACHE_ROOT`。
3. 运行 `python scripts/start_workbench.py --live`。已有 Dense/Sparse 索引应匹配同一语料。有多个旧 Sparse 版本时用 `KG_CRAG_LIVE_SPARSE_INDEX_VERSION` 选择基准。没有索引时可先在文献库上传并构建。
4. 使用外部模型时，在本地 `.env` 设置 `KG_CRAG_LLM_PROVIDER=openai-compatible`、`KG_CRAG_LLM_MODEL` 和 `KG_CRAG_LLM_API_KEY`。服务商有独立接口地址时设置 `KG_CRAG_LLM_BASE_URL`。默认 `mock` 只用于本地开发。预热、重排、Graph、Critic 由服务端配置控制。外部网页补查还要求配置搜索服务、用户许可及内部证据不足。

`/health` 检查进程，`/ready` 检查可用模式、预热和降级。`--live` 只启用工作流。遇到 503，先用 `docker compose --profile stores ps -a qdrant` 检查容器。容器已存在但停止时，运行 `docker compose --profile stores start qdrant`。若工作台已报告预热失败，启动 Qdrant 后重新启动工作台，待侧栏显示「实时问答已就绪」再提问。需要关闭 Qdrant 时可执行 `docker compose stop qdrant`。

实时查询的生成或重写超出剩余预算时，API 返回保守结果，`stop_reason` 为 `budget_exhausted`。可在侧栏查看停止说明。需要排查时，从 Trace 的 `answer_generation_skipped` 事件查看 `budget_dimensions`。若已经发生实际的生成失败，保留 `generation_failed` 和对应的 Trace 事件。

### Compose

| 目的 | 命令 |
|---|---|
| API + Vue 的固定回放 | `docker compose --profile replay up --build` |
| 启动本地存储 | `docker compose --profile stores --profile graph up -d` |
| 启动全部服务 | `docker compose --profile full up --build` |

Vue 与 API 宿主机端口分别默认为 7860 和 8000，均绑定回环地址。Compose 实时模式可设置 `KG_CRAG_ENABLE_LIVE_QUERY=true`，Qdrant 默认连接 Compose 服务，可用 `KG_CRAG_COMPOSE_QDRANT_URL` 覆盖。API、Vue、Qdrant、Neo4j 的内存上限分别为 2、1、3、3 GiB。数据路径见 `.env.example` 和 `docker-compose.yml`。

## PDF 文献库与构建

文献列表每页显示 10 篇。页脚支持上一页、下一页，也可以输入页码并按回车或点击「跳转」。

1. 上传单篇 PDF，相同内容复用同一文献记录。选择文献后点击「在新标签页打开 PDF」，可翻页、缩放和全屏阅读。浏览器限制全屏时，阅读器仍占满标签页。
2. 实时模式下点击「构建索引」，查看解析、向量索引、关键词索引和校验阶段。候选包含基准快照与所选论文。构建使用本地 Embedding，在线 LLM 和 Web 调用预算为零。
3. 校验后点击「启用新索引」。候选未启用或构建失败时，已有快照继续查询。需要回退时可选择「恢复上一版索引」。
4. 点击实时回答正文中的引用编号、下方引用列表或证据侧栏中的原文链接，可在新标签页定位到本地 PDF。页码缺失或越界时会打开首页并提示。原文不可读时，阅读器显示错误。有效外部链接打开来源网页。

「已入索引」表示文献出现在活动快照或基线索引中。若无快照，界面显示「尚无索引」。若配置或索引元数据无法读取，则显示「索引状态待确认」。实时环境可构建、启用和恢复索引，快照标识及任务诊断可通过 API 查看。

每篇限 50 MiB、500 页，文献库限 200 篇。构建单并发，默认时限 30 分钟。上传、任务和候选 Sparse 在 `KG_CRAG_LIBRARY_DATA_ROOT` 下保存，默认为 `data/workbench`。默认本地文件上限 4 GiB，可用 `KG_CRAG_LIBRARY_STORAGE_LIMIT_BYTES` 收紧。Dense 候选保存在独立 Qdrant 集合。

## 公共接口

| 路径 | 用途 |
|---|---|
| `GET /health`、`GET /ready` | 存活与依赖就绪 |
| `POST /v1/queries`、`GET /v1/traces/{trace_id}` | 单问题查询与脱敏 Trace |
| `GET /v1/documents/{paper_id}`、`POST /v1/ingestion/runs` | 论文摘要、受控摄取 |
| `GET`、`POST /v1/library/documents` | 列表提供 `index_status` 和逐篇 `indexed`，上传使用单个 `application/pdf` 请求体与 `filename` 参数 |
| `GET /v1/library/documents/by-id`、`GET /v1/library/documents/by-id/pdf` | 以 `paper_id` 读取详情和 PDF |
| `POST /v1/library/builds`、`GET /v1/library/builds/{build_id}` | 创建和查询构建任务 |
| `POST /v1/library/snapshots/{snapshot_id}/activate` | 启用候选或恢复已验证快照 |

对话记录保存在当前工作台页面的内存里，刷新页面、关闭标签页或点击「新对话」后会丢失。每次 API 请求只发送当前问题。查询和摄取默认限时 120 秒。排障时可用错误信封的 `request_id` 关联本地日志，并使用查询响应的 `trace_id` 请求 Trace 摘要。Trace 提供工作流事件、状态和用量线索，`failure_category` 可用于区分 Provider、结构和证据绑定问题。回答和 Web 的诊断见[专题手册](grounded_answer.md)。

## 验收记录

2026-11-26 使用内置 Voyager 问题复现了实时生成预算不足导致的 500。修复后用同一问题和真实模型复测，返回 HTTP 200、`budget_exhausted` 和 1 条引用。新版正文省略诊断尾注，Trace 记录重写受累计上下文字符数限制。验收关闭外部网页搜索。

提高回答阶段累计字符数后，使用相同 Voyager 问题复测。结果为 HTTP 200、`accepted`，包含 3 条引用。Trace 无生成预算跳过事件。

2026-11-26 通过浏览器验证了三个侧栏回放、回放期间保留实时草稿、精简后的检索摘要和 PDF 新标签页。模拟错误和索引回退验证了界面隐藏操作标识与原始诊断。开发者仍可从 API 读取回放 Trace。

2026-11-25 通过浏览器验证了三个回放、中文检索过程、文献库索引标记、PDF 新标签页和全屏。引用跳页使用模拟实时响应和实际本地 PDF 验证，并检查了页码越界与找不到文件时的提示。

此前的 Windows 单端口验收覆盖三个固定回放、现有论文 PDF 预览、端口冲突诊断和前端产物复用。Compose 完成了配置校验。

2026-11-25 验证了三个固定回放、窄屏导航、证据面板、错误和请求取消。双页合成 PDF 使用本地 BGE-M3、临时 Qdrant 和 SQLite 完成构建与启用，约 29 秒，其中 Dense 约 27 秒。确定性生成替身返回的引用可跳到第 1 页，重启后活动快照仍可用。

2026-10-07 用 `glm-5.3-flash` 对 Voyager、AgentBench、CAMEL 做过有界实时验收。关闭 Web、Graph、Critic 和重排，三题各一次模型调用，分别返回 2、3、1 条内部引用。应用验收独立于[正式评测](evaluation_observability.md)。
