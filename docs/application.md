# 工作台运行手册

Vue 工作台通过公共 FastAPI 接口提供问答、证据诊断和 PDF 文献库。首次运行先按[仓库首页](../README.md)安装依赖。

## 启动与关闭

从仓库根目录运行 `python scripts/start_workbench.py`，访问 <http://127.0.0.1:7860>。脚本使用项目的 `.venv`，复用或构建 `ui/dist`，在同一回环端口提供 Vue 和 API。按 `Ctrl+C` 关闭，端口冲突时可加 `--port 7862`。

默认使用固定回放。可选「内部证据充分」「缺口识别与纠错」或「证据不足时停止」，结果标明 `demo-replay-v1` 和非正式实验状态。实时失败时界面显示安全错误，回放需手动选择。

开发前端时，可在两个终端分别运行 `kg-crag-api` 和 `npm --prefix ui run dev`。Vite 默认转发到 `http://127.0.0.1:8000`，可在 Vite 终端设置 `KG_CRAG_UI_API_BASE_URL`。

### 实时问答与构建

1. 准备 Qdrant。本机 Docker 可运行 `docker compose --profile stores up -d qdrant`，已有服务可用 `KG_CRAG_QDRANT_URL` 配置。
2. 用 `python scripts/prepare_demo_models.py` 查看固定模型计划，加 `--confirm-download` 准备模型，或加 `--local-files-only` 验证已有缓存。缓存根为 `KG_CRAG_MODEL_CACHE_ROOT`。
3. 运行 `python scripts/start_workbench.py --live`。已有 Dense/Sparse 索引应匹配同一语料。有多个旧 Sparse 版本时用 `KG_CRAG_LIVE_SPARSE_INDEX_VERSION` 选择基准。没有索引时可先在文献库上传并构建。
4. 在线生成需在本地 `.env` 配置 `KG_CRAG_LLM_PROVIDER=openai-compatible` 和相应 `KG_CRAG_LLM_*`。预热、重排、Graph、Critic 由服务端配置控制。Web 还要求可信 Provider、当前请求许可及内部证据不足。

`/health` 检查进程，`/ready` 检查可用模式、预热和降级。需要关闭 Qdrant 时可执行 `docker compose stop qdrant`。

### Compose

| 目的 | 命令 |
|---|---|
| API + Vue 的固定回放 | `docker compose --profile replay up --build` |
| 启动本地存储 | `docker compose --profile stores --profile graph up -d` |
| 启动全部服务 | `docker compose --profile full up --build` |

Vue 与 API 宿主机端口分别默认为 7860 和 8000，均绑定回环地址。Compose 实时模式可设置 `KG_CRAG_ENABLE_LIVE_QUERY=true`，Qdrant 默认连接 Compose 服务，可用 `KG_CRAG_COMPOSE_QDRANT_URL` 覆盖。API、Vue、Qdrant、Neo4j 的内存上限分别为 2、1、3、3 GiB。数据路径见 `.env.example` 和 `docker-compose.yml`。

## PDF 文献库与构建

1. 上传单篇 PDF，可预览、翻页和缩放。相同内容复用同一文献记录。
2. 实时模式下点击「构建索引」，查看解析、Dense、Sparse 和校验阶段。候选包含基准快照与所选论文。构建使用本地 Embedding，在线 LLM 和 Web 调用预算为零。
3. 校验后点击「启用新索引」。候选未启用或构建失败时，已有快照继续查询。需要回退时可选择「恢复上一版本」。
4. 点击问答的内部引用回到原文页。页码缺失时，阅读器会说明已打开首页。

每篇限 50 MiB、500 页，文献库限 200 篇。构建单并发，默认时限 30 分钟。上传、任务和候选 Sparse 在 `KG_CRAG_LIBRARY_DATA_ROOT` 下保存，默认为 `data/workbench`。默认本地文件上限 4 GiB，可用 `KG_CRAG_LIBRARY_STORAGE_LIMIT_BYTES` 收紧。Dense 候选保存在独立 Qdrant 集合。

## 公共接口

| 路径 | 用途 |
|---|---|
| `GET /health`、`GET /ready` | 存活与依赖就绪 |
| `POST /v1/queries`、`GET /v1/traces/{trace_id}` | 单问题查询与脱敏 Trace |
| `GET /v1/documents/{paper_id}`、`POST /v1/ingestion/runs` | 论文摘要、受控摄取 |
| `GET`、`POST /v1/library/documents` | 列表、上传单个 `application/pdf` 请求体，文件名用 `filename` 参数 |
| `GET /v1/library/documents/by-id`、`GET /v1/library/documents/by-id/pdf` | 以 `paper_id` 读取详情和 PDF |
| `POST /v1/library/builds`、`GET /v1/library/builds/{build_id}` | 创建和查询构建任务 |
| `POST /v1/library/snapshots/{snapshot_id}/activate` | 启用候选或恢复已验证快照 |

历史仅在浏览器展示，每次 API 请求只发送当前问题。查询和摄取默认限时 120 秒。用错误信封的 `request_id` 关联本地日志，以 Trace 的 `failure_category` 区分 Provider、结构和证据绑定问题。回答和 Web 的诊断见[专题手册](grounded_answer.md)。

## 验收记录

单端口启动在 Windows 验证了三个固定回放、现有论文 PDF 预览、端口冲突诊断和前端产物复用。Compose 本轮校验了配置，在线服务未启用。

2026-11-25 验证了三个固定回放、窄屏导航、证据面板、错误和请求取消。双页合成 PDF 使用本地 BGE-M3、临时 Qdrant 和 SQLite 完成构建与启用，约 29 秒，其中 Dense 约 27 秒。确定性生成替身返回的引用可跳到第 1 页，重启后活动快照仍可用。

2026-10-07 用 `glm-5.3-flash` 对 Voyager、AgentBench、CAMEL 做过有界实时验收。关闭 Web、Graph、Critic 和重排，三题各一次模型调用，分别返回 2、3、1 条内部引用。应用验收独立于[正式评测](evaluation_observability.md)。
