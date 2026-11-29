# 存储保留与空间排查

工作台索引需要候选快照保证 Dense 和 Sparse 一致发布；不需要永久保存每次整库构建。当前采用保留策略收敛历史副本，没有改为单集合增量更新。

| 数据 | 保留规则 |
| --- | --- |
| 原始 PDF、会话、解析产物、图事实 | 保留；不作为索引垃圾处理 |
| 当前与上一版索引 | 保留；上一版用于发布失败恢复和维护回退 |
| 排队/运行任务依赖及当前基准上的有效维护候选 | 保留；运行构建时整体延后回收 |
| 更旧的受管 Dense/Sparse 与快照清单 | 自动回收，失败重试 |
| 初始基线、未登记集合、越界路径和联接 | 不自动删除 |
| 当前固定版本的模型、Embedding 缓存、环境和前端依赖 | 保留，避免重下载和重算 |
| 开发检查缓存 | 统一 `.cache/{mypy,ruff,pytest}`；无需为每次检查复制目录 |

`LibraryIndexer` 在写 Dense 前保存候选清单，模型或构建失败也有归属依据。`LibraryService` 在启动、发布和失败后触发回收；长队列在两篇之间尝试，后台每 300 秒补偿。默认每批最多四个快照，整批远端操作受 45 秒上限约束，单次 Qdrant 请求上限十秒。有问答正在执行时延后，避免删除旧请求仍依赖的集合。失败不影响已经发布的索引；重复尝试幂等。

清理只按已登记快照匹配 `lib_<snapshot前32位>_<身份后缀>`，不会对整个 Qdrant 执行通配删除。Sparse 必须在工作台 `sparse/` 下，路径及父目录不能包含软链接或 Windows 联接。先删 Dense，再删 Sparse，最后移除清单；中途失败保留清单重试。任务 JSON 继续保留审计信息，原有会话引用读取原始 PDF，不依赖旧检索集合。

配置为 `KG_CRAG_LIBRARY_SNAPSHOT_GC_ENABLED=true`、`KG_CRAG_LIBRARY_SNAPSHOT_GC_INTERVAL_SECONDS=300`、`KG_CRAG_LIBRARY_SNAPSHOT_GC_BATCH_SIZE=4`。需要暂停自动回收可显式关闭；会恢复历史副本增长。修改代码后重启工作台，新的保留策略才生效。

维护脚本通过运行中服务调用同一把索引变更锁，不会在外部绕过问答保护：

```powershell
python scripts/cleanup_library_storage.py
python scripts/cleanup_library_storage.py --apply
```

第一条仅返回计划，第二条执行一批。返回 `deferred=true` 表示在用，稍后再试；`errors` 表示待排查或重试。自定义端口使用 `--url http://127.0.0.1:7862`。对应维护接口是 `POST /v1/library/maintenance/cleanup?apply=false`，不放普通用户页面。服务未启动时脚本不会直接删文件。

## 分段与快照的实际成本

每篇构建仍会建立完整候选集合，因此新增一篇的开销不等于该 PDF 大小。只有新文本需要本地向量计算，集合及其分段仍有物理预分配成本；构建期间当前、上一版与新候选会短暂共存。问答长时间占用时历史回收也会延后，磁盘占用不是绝对常量。

新集合的 `vector_collection.default_segment_number` 默认为 2，用于本地小语料；参数不参与向量集合身份，不要求重新 Embedding。旧集合不会因改配置立即变化，可由开发者显式使用 Qdrant `update_collection` 调整优化器目标；本轮未启动已停止的容器或修改旧集合。目标不是即时硬限制，优化器异步运行，分段数可能暂时超过目标。[Qdrant 优化器说明](https://qdrant.tech/documentation/ops-optimization/optimizer/)

## Docker 与开发缓存

Docker BuildKit 保留中间层来加速构建，属于整台 Docker Engine 的共享存储，不能视为本项目独占。机器检查到的默认 GC 已启用，但 `defaultKeepStorage` 是 20 GB，所以“有自动回收”不等于“立即清掉所有旧层”。GC 结合空间与年龄工作，这个值是保留目标而非磁盘硬配额。[Docker GC 说明](https://docs.docker.com/build/cache/garbage-collection/)

本项目 Dockerfile 先按 pyproject 安装依赖，再复制源码并 `pip install --no-deps .`；源码变更复用大依赖层。普通本地启动只启动 Qdrant，不构建 Python 镜像。Compose 初次或代码变化时 `up -d --build`；仅重启已有镜像用 `up -d`，无需反复请求构建。

若希望全局更积极回收，可在 Docker Desktop 的 Docker Engine 配置中保留其他字段，将 `builder.gc.defaultKeepStorage` 从 `20GB` 调至 `2GB`，保持 `enabled=true`。这是所有项目共用策略，会降低其他项目的构建复用率，需要用户决定并在合适时机应用引擎重载。本项目不在启动时自动执行全局 `prune`，也不自动删除镜像或卷。Docker 虚拟磁盘的宿主空间回收还受 WSL/VHDX 行为影响，不能把文件逻辑长度当作实际分配空间。

Mypy 缓存解析和类型信息，Ruff 缓存检查结果，pytest 缓存失败项；这些是开发加速数据，不是运行依赖。现在仅使用 `.cache/` 中的固定目录，停止检查后可以整体删除，下次检查重建。pytest 成功测试的临时目录自动清除，只为失败保留最近一轮，避免验收样本越积越多。临时截图、浏览器诊断和 smoke 文件不进入运行流程，临时实验应使用临时目录上下文并在结束时清理。

## 本轮实际清理与边界

2026-11-29 额外清理约 2.40 GiB：未引用的旧 bge-m3 权重约 2.12 GiB、旧检查缓存约 0.28 GiB，以及历史 smoke、截图和浏览器诊断。保留当前固定模型版本及重排模型。先前已删除的四套旧 Dense/Sparse 不重复计入本轮，剩余小清单由新策略启动后处理。

可访问的 D 盘目录扫描约 8.65 万个，未发现仓库外可确认属于本项目的冗余副本；其他项目的浏览器缓存、镜像与共享构建缓存未误删。pip/npm 默认下载缓存位于 C 盘，不是本轮 D 盘增长来源。检查时 Qdrant 及其他 Docker 容器均停止，未进行在线索引更新或真实问答验证。

Windows 分页文件因系统内存压力增长，不能当作项目缓存直接删除。此前观测到的应用模型占用与多个运行时常驻是内存压力来源，但没有证据证明存在无限增长的内存泄漏；本轮没有实现共享模型池或修改分页配置。减少旧快照和构建层不能保证整个 D 盘永远不增长，原稿、当前索引和系统内存压力仍需区分。

后续排查先看 `docker system df` 与工作区各目录大小，再看系统分页文件；清理前先确认归属。不要执行 `docker system prune --volumes` 或手工删除当前 Qdrant 数据目录。

本轮验证：`pytest -W error` 为 500 通过、6 跳过（包含当前 Windows 用户无法创建软链接的用例）；Ruff 检查和格式、208 个源文件 Mypy、Schema 快照、Compose 配置以及 OpenSpec 全部 20 项校验通过。没有构建 Docker 镜像，以免空间治理期间产生新的大构建层；新集合优化器参数通过内存客户端验证传递，真实分段收敛仍待之后运行观察。
