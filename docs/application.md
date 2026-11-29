# 工作台运行手册

索引自动保留当前版、上一版和有效候选，启动、发布及后台周期回收旧受管副本；在途问答或构建时延后。开发缓存统一到 `.cache/`。安全维护、Docker GC 和真实空间边界见[存储生命周期](storage_lifecycle.md)。

当前存储、语义充分性、原生流及滚动摘要见[问答可靠性说明](query_reliability.md)。近期答案参与追问理解，新会话保存可重启读取的脱敏诊断。历史记录兼容保留。

直接提问即可获得原始表格数值，由回答模型据此推导排序、差值等结论；文献详情通过 PDF 阅读原文，不再单设原表浏览器。引用 PDF 支持摘录高亮、附近页定位与原表区域匹配。自动处理、图缓存和用量配置见[证据质量说明](evidence_quality.md)。

## 查询规划

实时启动默认启用 `corrective_workflow.queries`。规划沿用现有模型与地址，使用独立的低推理强度客户端，每次调用计入内部模型预算。Dense 使用语义问句，BM25 使用关键词，Web 使用短搜索词。补查输入缺失需求、有限证据摘要和此前查询，完整问题继续用于重排和回答。

规划错误、超时和预算不足时使用有界回退。可用 `queries.enabled=false` 关闭规划。首次匹配论文的自动摘要扩展已停用。证据需求标签描述待回答内容，实际查询摘要见 `initial_query_planned`、`action_executed` 和 `web_query_planned` Trace。

Vue 工作台通过公共 FastAPI 接口提供问答、证据诊断和 PDF 文献库。首次运行先按[仓库首页](../README.md)安装依赖。

## 启动与关闭

从仓库根目录运行 `python scripts/start_workbench.py --live`，访问 <http://127.0.0.1:7860>。脚本使用项目的 `.venv`，复用或构建 `ui/dist`，在同一回环端口提供 Vue 和 API。按 `Ctrl+C` 关闭，端口冲突时可加 `--port 7862`。

实时启动会检查默认本地 HTTP 6333 的 Qdrant 就绪状态，已可用时直接复用；否则要求 Docker Desktop 已打开，并执行 `docker compose --profile stores up -d --no-deps qdrant`，默认等待 60 秒。可用 `--qdrant-wait 120` 延长，范围 1–180 秒；镜像拉取/Compose 命令另受 120 秒上限约束。退出应用不停止数据库、不删除卷。无 `--live` 不访问 Docker；自定义远程、HTTPS、端口或代理路径不自动管理容器，按原 readiness 判断；`--no-start-qdrant` 可显式退出自动准备。不会自动打开 Docker Desktop 或启动 Neo4j。

待侧栏显示实时问答就绪后，输入科研问题或从首页选择真实论文问题。若省略 `--live`，工作台可用于浏览原文和已有对话，实时问答处于未就绪状态。

「查看证据与检索过程」展示检索来源、证据缺口、补查结果、结束原因和简明用量。输入框左下方直接提供「研究深度」和「允许网页搜索」两项。点击深度打开三档滑动条，默认标准；每次发送时快照设置，后续调整不影响在途请求。网页搜索仍须内部证据不足才触发。

生成与全部核查期间只显示阶段进度，最终结果确定后模拟逐步显示，正文、段落和引用编号与最终结果一致，不展示首稿。此时点击「立即显示完整回答」会跳过动画；结果产生前「停止请求」仍取消生成。逐步显示时自动跟随，用户向上浏览会暂停，回底后恢复。其他会话运行时输入和发送禁用，侧栏保留转圈。

结构化实时链路默认启用 `KG_CRAG_LLM_JSON_MODE=true`。DeepSeek 模型显式关闭 thinking，避免低强度思考占满短 JSON 的输出空间；需要兼容不支持 JSON 模式的网关时可关闭此项。`.env` 不自动改写，其他模型沿用其推理配置。阶段用量及遗留预算修复见[研究预算说明](research_budget.md)。

开发前端时，可在两个终端分别运行 `kg-crag-api`（项目虚拟环境）和 `npm --prefix ui run dev`。在 Windows PowerShell 下可使用 `npm.cmd` 启动。Vite 默认转发到 `http://127.0.0.1:8000`，可在 Vite 终端设置 `KG_CRAG_UI_API_BASE_URL`。

### 实时问答与构建

1. 打开 Docker Desktop，默认本地 Qdrant 由启动脚本自动准备；手工管理也可运行 `docker compose --profile stores up -d qdrant`。已有自定义服务可用 `KG_CRAG_QDRANT_URL` 配置。
2. 用 `python scripts/prepare_demo_models.py` 查看固定模型计划，加 `--confirm-download` 准备模型，或加 `--local-files-only` 验证已有缓存。缓存根为 `KG_CRAG_MODEL_CACHE_ROOT`。
3. 运行 `python scripts/start_workbench.py --live`。已有 Dense/Sparse 索引应匹配同一语料。有多个旧 Sparse 版本时用 `KG_CRAG_LIVE_SPARSE_INDEX_VERSION` 选择基准。没有索引时可先在文献库上传并构建。
4. 使用外部模型时，在本地 `.env` 设置 `KG_CRAG_LLM_PROVIDER=openai-compatible`、`KG_CRAG_LLM_MODEL` 和 `KG_CRAG_LLM_API_KEY`。服务商有独立接口地址时设置 `KG_CRAG_LLM_BASE_URL`。默认 `mock` 只用于本地开发。预热、重排、Graph、Critic 由服务端配置控制。外部网页补查还要求配置搜索服务、用户许可及内部证据不足。

`/health` 检查进程，`/ready` 检查可用模式、预热和降级。`--live` 只启用工作流。遇到 503，先用 `docker compose --profile stores ps -a qdrant` 检查容器。容器已存在但停止时，运行 `docker compose --profile stores start qdrant`。若工作台已报告预热失败，启动 Qdrant 后重新启动工作台，待侧栏显示「实时问答已就绪」再提问。需要关闭 Qdrant 时可执行 `docker compose stop qdrant`。

实时查询的生成或重写超出剩余预算时，API 返回保守结果，`stop_reason` 为 `budget_exhausted`。可在侧栏查看停止说明。需要排查时，从 Trace 的 `answer_generation_skipped` 事件查看 `budget_dimensions`。若已经发生实际的生成失败，保留 `generation_failed` 和对应的 Trace 事件。

检索过程按「首次查询、补查、结果」显示，前两部分列实际渠道、查询和候选数，结果再说明覆盖、预算和具体失败。网页只出现在补查；候选不等于有效证据。完整输入与长度边界见[实际检索过程](retrieval_process.md)。来源评估失败、回答服务、格式或引用失败提供独立分类，详见[错误语义](grounded_answer.md)。最终核查独立于早期搜索成功，旧历史缺失记录不补造、不回写。

### Compose

表中 `--build` 适用于首次启动或代码改动；只是重启已有镜像时去掉该参数。依赖层与源码层已分开，常规启动不会执行全局缓存清理，详见[Docker 保留边界](storage_lifecycle.md#docker-与开发缓存)。

| 目的 | 命令 |
|---|---|
| API 离线回归和工作台浏览 | `docker compose --profile replay up --build` |
| 启动本地存储 | `docker compose --profile stores --profile graph up -d` |
| 启动全部服务 | `docker compose --profile full up --build` |

Vue 与 API 宿主机端口分别默认为 7860 和 8000，均绑定回环地址。Compose 实时模式可设置 `KG_CRAG_ENABLE_LIVE_QUERY=true`，Qdrant 默认连接 Compose 服务，可用 `KG_CRAG_COMPOSE_QDRANT_URL` 覆盖。API、Vue、Qdrant、Neo4j 的内存上限分别为 2、1、3、3 GiB。数据路径见 `.env.example` 和 `docker-compose.yml`。

## PDF 文献库与构建

文献页顶部与上传同行的搜索框按标题和编号查找全库，再分页返回十条；清空恢复全部文献。聊天搜索位于新对话上方，匹配聊天标题、问题和回答正文，最多返回 50 个匹配会话。搜索是字面匹配，不调用模型；过滤掉运行会话也不会解除全局单任务限制。结果可能有约 250ms 输入去抖。

会话行的编辑按钮可重命名，Enter 保存、Escape 取消；标题去除多余空白后为 1 至 80 字符。保存后刷新或继续提问不会覆盖名称。旧 SQLite 自动兼容添加自定义标题标记，不改写历史回答。

文献列表每页显示 10 篇，已入活动索引的论文排在未索引论文之前。页脚支持上一页、下一页，也可以输入页码并按回车或点击「跳转」。

列表和文献详情共享两秒的目录缓存，翻页无需反复读取全库元数据和基线索引；并发读取合并，上传、构建状态及索引启用立即失效，外部文件更改至多延迟缓存时限。`KG_CRAG_LIBRARY_CATALOG_CACHE_SECONDS` 可调至 0 禁用。分页控制传输和展示数量，缓存减少分页前的全库排序准备。

服务端根据 offset/limit 返回当前页十条，并在目录汇总后排序；当前没有 SQL 文献目录分页。冷读使用目录项元数据批量判断 PDF 可用性，配置按文件版本解析，启动预热目录。列表响应的 `Server-Timing: library;dur=...` 是后台目录处理毫秒数，可与浏览器 Network 的总等待比较，不包含完整渲染或网络耗时。首次加载仍受磁盘、CPU 与进程预热影响，不承诺固定时延。

1. 异步上传单篇 PDF，显示传输百分比和校验状态，相同内容复用同一文献记录。上传与构建期间可切到工作台其他页面，返回后保留状态。上传完成前关闭或刷新浏览器仍会中断，不支持断点续传。选择文献后点击「在新标签页打开 PDF」，可翻页、缩放和全屏阅读。浏览器限制全屏时，阅读器仍占满标签页。
2. 实时模式下点击「构建索引」，查看解析、向量索引、关键词索引和校验阶段。候选包含基准快照与所选论文。构建使用本地 Embedding，在线 LLM 和 Web 调用预算为零。
3. 校验和候选运行时预备成功后自动生效，无需手动启用。过程中原索引继续查询，发布失败保留旧索引；成功进度退出，只保留「已入索引」。已索引论文可「重新构建索引」，采用当前解析器。整体回退和手动发布仅保留维护 API。
4. 点击实时回答正文中的引用编号、下方引用列表或证据侧栏中的原文链接，可在新标签页定位到本地 PDF。页码缺失或越界时会打开首页并提示。原文不可读时，阅读器显示错误。有效外部链接打开来源网页。
5. 文献详情可「删除文献」，统一确认旧引用将失效，不扫描会话关联。已索引论文在后台从剩余精确处理版本构建一致快照并自动启用，成功后才移除文献；未索引论文无需重建。处理期间可切换问答页，失败或重启中断可重试。旧回答保留，点击删除论文的原文引用会提示失效。同一文件重新上传可恢复可读性，检索需再次构建。

构建支持持久化队列：当前任务处理时可继续选择其他文献「加入索引队列」。上传 PDF 旁的「索引队列」显示未完成数量，点击打开弹窗查看当前任务及等待顺序；长列表在弹窗内滚动，关闭或 Escape 不停止进度观察。等待项可取消，相同论文重复提交复用已有任务。单 worker 顺序执行，下一项开始时绑定最新发布快照，失败后继续下一篇。默认最多 200 个未完成任务，可用 `KG_CRAG_LIBRARY_BUILD_QUEUE_LIMIT` 收紧。

进度与文献选择独立；搜索、切页或刷新不取消后台任务。列表返回全局 `active_build` 和 `build_queue`，短暂读取失败重试。服务停止中断正在构建的任务，未开始的自动任务保留并在实时模式重启后接续；运行中的中断项需手动重试。排队期间配置改变会明确失败，不静默换配置。维护手动构建、删除和批任务与队列互斥，原文与缓存不删除。

删除是文献库和检索层的移除，按项目不变量保留后台原稿、解析和缓存，不提供磁盘擦除。旧快照包含已删除论文时禁止恢复，避免文献重新进入检索。目录状态保存在 `data/workbench/deleted.json`；删除任务使用已有 jobs，`operation=delete`，旧任务默认 `build`。若索引已切换而发布删除标记前发生进程故障，文献可能暂时未索引但仍可读，重试删除即可完成。

同一篇论文在回答下方和侧栏各显示一次标题，各片段使用与正文一致的编号。侧栏显示页码、章节及最多 180 字符的预览；独立 highlight_text 可携带最多 8,000 字符的原文窗口用于高亮。引用链接定位到页，多个同页片段仍可通过各自摘录核对。既有历史可能只有位置和编号。

「已入索引」表示文献出现在活动快照或基线索引中。若无快照，界面显示「尚无索引」。若配置或索引元数据无法读取，则显示「索引状态待确认」。实时环境可构建、启用和恢复索引，快照标识及任务诊断可通过 API 查看。

每篇限 50 MiB、500 页，文献库限 200 篇。构建单并发，默认时限 30 分钟。上传、任务和候选 Sparse 在 `KG_CRAG_LIBRARY_DATA_ROOT` 下保存，默认为 `data/workbench`。默认本地文件上限 4 GiB，可用 `KG_CRAG_LIBRARY_STORAGE_LIMIT_BYTES` 收紧。Dense 候选保存在独立 Qdrant 集合。

本地已有论文可用 `python scripts/expand_workbench_index.py PAPER_ID ...` 检查计划，每批最多 20 篇。追加 `--activate` 会构建并校验候选，随后启用并保留前一活动快照。脚本使用当前索引配置、本地向量模型和无在线调用的模型替身进行运行时校验。若工作台先于批任务启动，重启工作台即可使用新索引。可选图检索按活动快照选择同版本的 pilot 来源。

## 公共接口

| 路径 | 用途 |
|---|---|
| `GET /health`、`GET /ready` | 存活与依赖就绪 |
| `POST /v1/queries`、`GET /v1/traces/{trace_id}` | 单问题查询与脱敏 Trace |
| `POST /v1/queries/stream` | 工作台阶段流，仅发送进度和唯一最终核查结果，浏览器随后渐进显示 |
| `GET`、`POST /v1/conversations` | 查询本地会话列表或创建空会话 |
| `GET`、`DELETE /v1/conversations/{conversation_id}` | 恢复或删除会话及其轮次 |
| `PATCH /v1/conversations/{conversation_id}` | 持久化重命名，保留会话顺序和运行状态 |
| `GET /v1/documents/{paper_id}`、`POST /v1/ingestion/runs` | 论文摘要、受控摄取 |
| `GET`、`POST /v1/library/documents` | 列表提供 `index_status` 和逐篇 `indexed`，上传使用单个 `application/pdf` 请求体与 `filename` 参数 |
| `GET /v1/library/documents/by-id`、`GET /v1/library/documents/by-id/pdf` | 以 `paper_id` 读取详情和 PDF |
| `DELETE /v1/library/documents/by-id?paper_id=...` | 返回 202 删除任务，已删除详情、PDF、表格和定位返回 410 |
| `GET /v1/library/documents/by-id/tables`、`GET/POST /v1/library/documents/by-id/locate` | 读取原生表格、按引用摘录定位附近页 |
| `POST /v1/library/builds`、`GET /v1/library/builds/{build_id}` | 默认 `auto_activate=true` 的构建与查询；维护可显式传 false |
| `DELETE /v1/library/builds/{build_id}` | 取消未开始自动任务；运行或维护任务返回 409 |
| `POST /v1/library/snapshots/{snapshot_id}/activate` | 启用候选或恢复已验证快照 |

查询和摄取默认限时 120 秒。排障时可用错误信封的 `request_id` 关联本地日志，并使用查询响应的 `trace_id` 请求 Trace 摘要。Trace 提供工作流事件、状态和用量线索，`failure_category` 可用于区分 Provider、结构和证据绑定问题。回答和 Web 的诊断见[专题手册](grounded_answer.md)。

流式查询接收与单次实时查询相同的请求，响应为逐行 JSON。只交付 `stage` 和一个最终 `result`，失败时以 `error` 结束；前端忽略旧服务的 draft/delta，从最终结果模拟展示同一文本。生成尚未完成时关闭连接会取消请求；最终结果已完成时跳过动画保留成功历史。`research_depth` 可传 quick/standard/deep，省略即 standard。按用户决定，不推进断线后台会话任务和多用户。

## 对话历史与追问

首次发送实时问题会创建会话。「新对话」从空白会话开始，之前的对话仍可从侧栏恢复。切换会话、新对话或文献库会继续生成，所属会话在侧栏转圈；全工作台同一时刻只允许一个会话运行，其他标签页的第二个请求返回 409。点击停止或关闭连接会取消请求。删除会话会移除其全部轮次。

实时 API 可选传入 `conversation_id`。明确的新问题按原文检索。追问从本会话近期成功轮次寻找最近的独立问题，优先采用其中明确写出的对象，引用标题可用于确认全名或补充唯一主题。辅助来源不会覆盖明确主题。局限追问聚焦对象本身。存在多个候选、明确指向未确定的模型或方法，或找不到近期独立问题时，系统请用户补充。页面和历史保留原问题，模型收到补全后的当前问题与本轮证据。省略 ID 的请求仍做单轮查询。离线回归可通过 API 显式请求固定回放。

SQLite 数据默认位于 `data/workbench/conversations.sqlite3`。默认最多 30 个会话、每会话 200 轮。近期最多 3 轮完整问答，受 8,000 字符约束；较早轮次每新增 4 条生成最多 6,000 字符的有来源滚动摘要，并按需回读旧问答。历史帮助理解追问，不替代本轮检索。可通过 `.env.example` 中的 `KG_CRAG_CONVERSATION_*` 调整限额。

存在可用历史时，实时应用优先用一次模型调用判定是否改写。通过 `KG_CRAG_CONVERSATION_REWRITE_MODEL` 选用同一 Provider 的小模型，也可复用问答模型，默认使用低推理强度。默认限时 15 秒、最多 768 输出 token。模型收到本轮问题和有界的用户问题线索，近期完整答案在有界范围内进入改写，早期摘要和相关旧问答辅助理解，当前事实仍须重新检索。模型不可用或结果无效时回退到本地解析，可用 `KG_CRAG_CONVERSATION_REWRITE_ENABLED=false` 选择始终在本地处理指代。

进程意外退出时，运行中的历史轮次会在请求超时窗口结束后转为已取消。重新打开会话即可更新状态。

## 验收记录

2026-11-29：Python 全套 491 通过、5 跳过；前端 38 项测试及类型/生产构建通过，Ruff、格式、Mypy（206 源文件）、Schema 与 OpenSpec（19 项）通过。真实 Edge 配合合成 API 验证连续加入三篇、取消等待项及完成清理；检索三部分顺序、完整长查询尾部、网页仅在补查、具体核查失败和 350px 侧栏均通过。未调用真实模型或 Tavily，未变更用户当前索引。临时脚本、截图和浏览器配置已清理。

2026-11-28：本轮离线 Python 回归 481 通过、5 跳过，前端 35 项测试和生产构建通过。合成后端配合真实 Edge 验证文献跨页搜索、十条分页、聊天重命名、构建时切换文献和单次进度 503 后继续观察，以及自动发布后无残留成功控件。原 RAG PDF 第 3 页只读核对恢复全部 35 个原生块的顺序；未重建用户索引或调用在线问答，真实公式准确性仍待重建后验收。

2026-11-26 使用内置 Voyager 问题复现了实时生成预算不足导致的 500。修复后用同一问题和真实模型复测，返回 HTTP 200、`budget_exhausted` 和 1 条引用。新版正文省略诊断尾注，Trace 记录重写受累计上下文字符数限制。验收关闭外部网页搜索。

提高回答阶段累计字符数后，使用相同 Voyager 问题复测。结果为 HTTP 200、`accepted`，包含 3 条引用。Trace 无生成预算跳过事件。

2026-11-26 通过浏览器验证了检索摘要和 PDF 新标签页。模拟错误和索引回退验证了界面隐藏操作标识与原始诊断。

2026-11-25 通过浏览器验证了中文检索过程、文献库索引标记、PDF 新标签页和全屏。引用跳页使用模拟实时响应和实际本地 PDF 验证，并检查了页码越界与找不到文件时的提示。

此前的 Windows 单端口验收覆盖现有论文 PDF 预览、端口冲突诊断和前端产物复用。Compose 完成了配置校验。

2026-11-25 验证了窄屏导航、证据面板、错误和请求取消。双页合成 PDF 使用本地 BGE-M3、临时 Qdrant 和 SQLite 完成构建与启用，约 29 秒，其中 Dense 约 27 秒。确定性生成替身返回的引用可跳到第 1 页，重启后活动快照仍可用。

2026-10-07 用 `glm-5.3-flash` 对 Voyager、AgentBench、CAMEL 做过有界实时验收。关闭 Web、Graph、Critic 和重排，三题各一次模型调用，分别返回 2、3、1 条内部引用。应用验收独立于[正式评测](evaluation_observability.md)。

会话历史包含 started_at，首个提问、相邻提问间隔至少五分钟或跨本地日期时显示时间分隔；悬停提问可见精确时间。旧记录缺少时间时安全略过。

补查过程区分目标要点与实际语义／关键词查询；来源列表按首次出现去重。旧历史缺查询字段时不补造。数值工具已移除，表格接口仅浏览原值，旧 sort/difference 操作返回 422。
