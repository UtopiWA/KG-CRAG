# query-application Specification

## Purpose
把既有科研问答工作流包装为稳定、可诊断、资源有界的本地应用，同时确保界面、API、容器和回放不会复制领域逻辑、泄漏敏感内容或误用正式测试集。

## Requirements

### Requirement: 版本化且严格的公共 API

系统 SHALL 在 `/v1` 下提供单问题查询、论文摘要、受控摄取和 Trace 摘要资源，并 MUST 使用拒绝未知字段的严格请求与响应模型。公共响应只能包含有界答案、稳定引用、来源类别、facet/动作/预算摘要和脱敏诊断；完整正文、Prompt、私有推理、原始 Provider 响应、凭据和连接信息 MUST NOT 出现在公共模型中。

#### Scenario: 单问题查询返回可解释结果

- **WHEN** 客户端提交满足长度和模式约束的单个问题且应用服务成功完成
- **THEN** API 返回版本、request/trace ID、答案、稳定引用、来源类型、facet 覆盖、动作和预算摘要，且响应通过公共 schema 校验

#### Scenario: 公共投影使用回答阶段最终状态

- **WHEN** 回答工作流在初始 correction 之后执行二次内部检索并更新覆盖、冲突或动作历史
- **THEN** API MUST 投影回答终止时的 facet 状态、Evidence、冲突与完整动作历史，不得把回答前状态与回答后停止原因组合成同一响应
- **AND** Token 摘要 MUST 标明来自 Provider 实际 usage、保守估算或二者混合

#### Scenario: 未知字段或敏感输出被拒绝

- **WHEN** 请求包含未声明字段，或应用投影尝试写入完整正文、Prompt、原始响应、凭据或无界诊断
- **THEN** 系统在发布响应前拒绝输入或输出，并返回不含原始敏感值的结构化错误

### Requirement: 单一应用服务边界与可替换依赖

API 与 UI SHALL 只通过窄应用服务 Protocol 调用现有查询、论文、摄取和 Trace 能力。HTTP 路由和界面 MUST NOT 直接构造 Retriever、数据库或模型 Provider，也 MUST NOT 重算路由、充分性、纠错或回答决策；默认测试 MUST 可注入确定性替身而不访问网络或启动外部服务。

#### Scenario: HTTP 层复用现有工作流决策

- **WHEN** 查询应用服务返回 Evidence、facet、动作、停止原因和预算结果
- **THEN** API 只执行严格公共投影并保持稳定 ID 与顺序，不增加、删除或重新判断领域决策

#### Scenario: 默认测试隔离外部依赖

- **WHEN** 在未启用真实服务开关的情况下构造测试应用
- **THEN** 应用只注入替身或回放实现，且不得创建 LLM、Web、Qdrant 或 Neo4j 客户端

### Requirement: 有界摄取、超时、取消与错误语义

摄取 API SHALL 默认为 dry-run，实际运行 MUST 要求显式确认并受论文数、文件大小、并发和总时长的代码硬上限约束。所有 API 调用 MUST 具有请求关联 ID 和超时；输入错误、状态冲突、依赖不可用、预算停止、超时/取消与内部错误 MUST 使用稳定错误码区分。客户端取消或服务超时后，系统 MUST 停止尚未开始的外部调用，且不得把部分结果表示为完整成功。

#### Scenario: 受控摄取在硬上限内执行

- **WHEN** 客户端显式确认实际摄取且输入、批量、文件和超时均在硬上限内
- **THEN** 系统调用已有摄取入口并返回逐项状态、稳定产物引用和完整/部分结果标志

#### Scenario: 超时阻止后续副作用

- **WHEN** 查询或摄取达到配置超时，或客户端在下一次外部调用前取消请求
- **THEN** 系统返回结构化超时/取消状态，停止后续 LLM、Web 或摄取调用，并保留已完成原子产物的真实状态

### Requirement: 存活、就绪与明确降级状态

系统 SHALL 分离进程存活与依赖就绪语义：`/health` 只表明 API 进程可响应，`/ready` MUST 以有界结构报告必需和可选组件的就绪、未启用或降级状态。状态响应 MUST NOT 泄漏密钥、连接串、内部路径或异常堆栈；可选 Graph 或 Web 不可用不得错误地把其他可用路径标记为整体宕机。

#### Scenario: 可选 Graph 未启用

- **WHEN** API 正常且 Dense/Sparse 或回放路径可用，但 Neo4j profile 未启动
- **THEN** `/health` 返回存活，`/ready` 将 Graph 标为未启用或降级，并准确报告仍可使用的查询模式

#### Scenario: 必需依赖未就绪

- **WHEN** 实时模式需要的必需存储或模型不可用
- **THEN** `/ready` 和查询错误返回稳定组件类别与可重试状态，不返回底层异常、地址或凭据

#### Scenario: 实时模型显式预热

- **WHEN** 实时模式启用模型预热且固定 revision 的 BGE 或重排器仍在加载
- **THEN** `/health` 继续可响应，`/ready` 将实时组件标记为 `warming`，实时查询返回可重试状态而不是无反馈地阻塞，回放查询仍保持可用
- **AND** 模型加载不得阻塞 API 事件循环，完成后状态转为 `ready`，失败则转为不泄漏路径或底层异常的 `degraded`

### Requirement: 任意问题进入真实且有界的问答工作流

实时模式 SHALL 接受任意非空且满足公共长度约束的问题，不得要求问题具有预置 question ID、fixture 或回放案例。系统 MUST 通过单一应用服务编排既有 facet 生成、Dense/Sparse Hybrid 检索、充分性判断、有界纠错和 grounded answer；Graph MUST 保持可选，Web 只有在内部知识不足、请求允许且可信来源门禁通过时才可触发。每次请求 MUST 返回带稳定引用的有依据回答、明确的保守知识边界或结构化失败之一，且不得为了给出答案而绕过证据与预算门禁。

#### Scenario: 非 fixture 问题获得有依据回答

- **WHEN** 用户提交一个未出现在回放或评测 fixture 中的问题，且当前内部语料能够覆盖其必需 facet
- **THEN** 系统运行真实检索与回答工作流，返回带内部 Evidence 引用、检索路径、facet 覆盖、预算和 Trace 的实时结果

#### Scenario: 复杂问题使用有界 Facet LLM

- **WHEN** 问题被规则分析识别为复杂问题且 Facet LLM 已配置
- **THEN** 系统 MUST 在初始检索前最多调用模型一次，以严格 Schema 生成证据需求并把实际或保守估算用量计入纠错预算
- **AND** `required=true` 的需求 MUST 只拆分用户明确询问的子问题，不得自行增加论文原文确认、背景、实验指标、组件或比较维度；Provider 返回的可选需求不得被提升为必需项
- **AND** 生成结果 MUST 在运行身份中冻结并由后续工作流复用；非法、超时或失败响应 MUST 整批回退规则 facet，不得接纳部分候选或重复隐藏调用

#### Scenario: 多证据问题保留有界证据包

- **WHEN** Dense 与 Sparse 共同召回支持多个必需 facet 的不同片段
- **THEN** 融合、重排、充分性选择与回答上下文 MUST 使用一致且可配置的有界候选规模，使最多 12 条选定 Evidence 能进入回答阶段，而不突破 16000 字符上下文上限
- **AND** 同论文扩展片段 MAY 作为有界上下文进入候选，但只有命中目标实体与 facet 条件的 Evidence 才能建立覆盖；ACL、LLM、Chain-of-Thought 等泛词不得单独把其他论文判为充分

#### Scenario: Tavily Web 兜底受三重门禁

- **WHEN** 内部证据不足且部署已配置 Tavily Provider 与密钥，并且当前请求显式允许 Web
- **THEN** 系统 MAY 执行最多一次、最多 5 条可信来源结果的搜索，并把结果标记为外部 Evidence
- **AND** 中文问题与英文结果 MAY 通过明确的论文简称或实体组合建立待复核绑定，且标题与摘要仍须经过可信域名、引用及回答检查
- **AND** 缺少 Provider、密钥或请求许可时 MUST 不执行搜索，也不得把 Web 描述为已成功启用

#### Scenario: 语料内组件问题不被无关数字阻塞

- **WHEN** 用户询问论文中的组件或流程，命中正文同时包含年份、编号、实验指标或与该命题无关的否定表达
- **THEN** 系统只依据同一可比命题判断冲突；无关数字和否定词不得把已充分 Evidence 标为冲突或缺失

#### Scenario: 任意问题超出可用知识

- **WHEN** 用户问题未获得充分内部证据，且 Web 未允许、不可用或仍不能补全必需 facet
- **THEN** 系统返回说明缺失 facet 和已尝试路径的保守知识边界，不生成未经 Evidence 支持的确定性结论

#### Scenario: 回放不能冒充任意问题处理

- **WHEN** 实时问题与某个固定回放问题文本相似或依赖发生失败
- **THEN** 系统仍按实时工作流处理或返回结构化失败，不得通过文本匹配自动返回回放答案

### Requirement: 只消费公共 API 的文献问答界面

主界面 SHALL 提供会话展示、输入、发送、停止、清空、真实文献示例问题与独立证据区。界面 MUST 仅通过版本化 HTTP API 提交实时查询和读取证据诊断。用户可在输入区旁控制实时查询的 Web 许可。Prompt、阈值、路由和工具选择由服务端配置与工作流决定。

同一界面会话 SHALL 保存展示历史。每次查询 MUST 仅发送当前问题及公开控制项。工作台 MUST NOT 提供固定回放入口或展示固定回放结果。

#### Scenario: 连续提交两个独立问题

- **WHEN** 用户在一个会话中依次提交两个问题
- **THEN** 界面显示两轮，第二个 API 请求只包含第二个问题和公开控制项

#### Scenario: 停止或清空时仍有请求正在执行

- **WHEN** 用户停止当前请求或清空会话，随后先前请求返回
- **THEN** 界面取消正在等待的客户端请求，停止状态或清空结果保持有效，迟到的响应不能写入会话

#### Scenario: 实时依赖未就绪

- **WHEN** 实时服务预热或返回依赖不可用、超时或预算停止
- **THEN** 界面提供相应的简明中文提示或保守结果，原始错误和请求标识不显示在界面

### Requirement: 问答证据与诊断的可读展示

回答 SHALL 以白色为主背景，主要交互使用统一蓝色，保留 KG-CRAG 自有标识。主区 MUST 优先显示对话和输入，证据区 MUST 能与回答对应。桌面端可并列阅读证据，窄屏可通过可关闭的证据区访问同一内容。发送、停止、清空及证据区切换 MUST 支持键盘操作并显示焦点。重要状态 MUST 同时使用文字或可访问标签。

每轮 MUST 展示答案和来源分类，提供可展开的引用、证据覆盖、检索路径、纠错动作和停止原因。实时查询 SHALL 提供简明用量。内部 Chunk、Dense、Sparse、Graph 与 Web 来源 MUST 按公共字段区分。覆盖变化 MUST 以服务端观测为依据。诊断不可用时 MUST 保留已返回的回答和可见引用。Trace 和技术诊断代码仅通过公共 API 提供。

#### Scenario: 用户核对证据与纠错经过

- **WHEN** 回答包含内部与外部引用，并有关联证据需求或纠错动作
- **THEN** 界面使用稳定引用 ID 与 Evidence ID 对应回答和证据区，展示来源标签和服务端顺序
- **AND** 用户可用中文查看覆盖状态、检索来源、补查结果、停止原因及简明资源用量

#### Scenario: Trace 缺失或访问失败

- **WHEN** Trace 未请求、不可用或历史事件缺少初始覆盖
- **THEN** 界面继续显示回答、引用和响应中的覆盖状态，不推测覆盖变化

#### Scenario: 窄屏和键盘仍可完成问答

- **WHEN** 用户在窄屏使用键盘访问问答和证据
- **THEN** 关键控件仍可操作，焦点可见，打开、关闭证据后可回到对应回答，文字状态可独立于强调色理解

### Requirement: 工作台按本地 UI profile 启动

应用 SHALL 提供仅绑定本机的单命令工作台入口，并继续支持现有 Compose 的按需服务边界和最小回放 API。单命令入口 MUST 在同一端口提供 Vue 与 API，实时工作流需显式启用。工作台 SHALL 使用 Vue。

#### Scenario: 宿主机以单命令启动

- **WHEN** 用户从本机运行工作台启动脚本
- **THEN** 单个地址提供 Vue、`/ready` 和 `/v1` 接口。启用实时工作流后可提交当前科研问题

#### Scenario: 构建产物不存在或端口被占用

- **WHEN** 启动所需的前端构建产物缺失、构建失败或指定端口已被占用
- **THEN** 系统准备缺失产物，或以清楚的错误退出；已运行的服务和运行数据不受影响

#### Scenario: 最小回放启动

- **WHEN** 用户在未启用实时工作的情况下启动工作台
- **THEN** 用户可浏览已有文献和对话记录，界面提示实时问答尚未就绪
- **AND** 固定案例仅可通过兼容 API 请求

### Requirement: 显式且版本化的离线回放

系统 SHALL 为 API 客户端和离线回归保留三个小型脱敏回放案例。回放 MUST 具有稳定 fixture 版本、固定公共响应与 Trace 摘要。API MUST 明确返回模式、版本和回放提示。实时依赖失败时系统 MUST NOT 静默返回回放结果。

#### Scenario: 用户显式选择回放

- **WHEN** API 客户端显式请求已知回放案例
- **THEN** 系统无需数据库、模型或网络即可返回确定性结果，并在 API 响应中保留回放模式和版本标签

#### Scenario: 实时模式依赖失败

- **WHEN** 用户请求实时模式但必需依赖不可用
- **THEN** 系统返回依赖未就绪或降级响应，不得自动以回放内容返回成功

### Requirement: 按需、持久且资源有界的本地打包

API、UI、Qdrant 和 Neo4j SHALL 通过显式 Compose profile 按需启动，并 MUST 提供健康检查、资源限制和可配置持久化/模型缓存路径。未选择的 profile MUST NOT 常驻；Graph MUST 保持可选。镜像 MUST NOT 包含 `.env`、密钥、论文、模型权重、缓存、数据库卷或运行报告。完整应用以内存峰值低于 10 GB 为目标，超过 12 GB 的配置或观测 MUST 阻止继续加载可选模型/服务并给出恢复说明。

#### Scenario: 最小回放 profile 启动

- **WHEN** 用户只启用最小回放所需 profile
- **THEN** API 可完成三个固定案例，Qdrant、Neo4j、BGE、重排器和在线模型均不被启动或加载

#### Scenario: 持久化路径空间不足

- **WHEN** 配置的数据库或模型缓存路径不可写、空间不足或超过资源硬边界
- **THEN** 系统在下载模型、重建索引或启动可选重服务前失败，并报告安全的配置项和迁移/清理建议

#### Scenario: 一次性准备固定模型

- **WHEN** 用户显式运行模型准备入口
- **THEN** 系统只准备配置中固定 revision 的 BGE 与可选重排器，并把两者写入同一个可配置缓存根目录
- **AND** 后续实时启动 MUST 默认只从该目录解析固定模型、禁止上游库进行远端版本或配置探测，回放启动仍不得加载这些权重

### Requirement: 演示验收与正式评测隔离

应用验收 SHALL 只使用开发侧小型 fixture、替身或回放，并 MUST 覆盖三个固定案例、Trace 下钻、超时取消和依赖降级。验收流程 MUST NOT 读取统一评测 test split、接受正式测试确认标志、创建正式测试锁或把烟雾结果发布为实验结论。

#### Scenario: 固定案例端到端验收

- **WHEN** 在干净环境运行应用烟雾测试
- **THEN** 三个案例均通过 API 和公共投影完成，且运行记录明确标记为开发演示而非正式评测

#### Scenario: 演示命令尝试消费正式测试

- **WHEN** 应用验收输入引用 test split、正式运行确认或正式测试锁路径
- **THEN** 系统在读取测试题正文或调用被评系统前拒绝执行，并保持现有正式测试状态不变

### Requirement: 文献索引状态与原文阅读

文献库 SHALL 根据本地活动快照或基线报告索引成员关系，并将实时运行开关与索引归属分开显示。工作台 SHALL 在新标签页打开可定位的本地 PDF。

文献库 MUST 隐藏快照、构建标识和原始故障消息，包括在提示、工具提示和链接文本中的显示。配置与底层诊断保留在运行手册及既有 API。

#### Scenario: 回放模式下存在本地索引

- **WHEN** 实时问答关闭但本地索引可读取
- **THEN** 文献库依然标记已加入索引的论文，并提示实时问答与构建未开启

#### Scenario: 索引不存在或无法验证

- **WHEN** 系统没有快照或无法读取索引元数据
- **THEN** 文献库区分无索引和状态待确认，并继续提供原文浏览

#### Scenario: 跳转到指定文献页

- **WHEN** 用户使用翻页按钮或输入有效页码
- **THEN** 列表显示目标页及总页数，每页最多 10 篇
- **AND** 空白、小数或超出范围的页码得到提示并保持当前列表

#### Scenario: 打开论文原文

- **WHEN** 用户从文献库打开可用 PDF 或点击带论文编号的实时内部引用
- **THEN** 工作台在新标签页打开独立阅读器，并定位有效引用页码
- **AND** 阅读器支持翻页、缩放及可用时的浏览器全屏，反馈无效页码和原文读取失败

### Requirement: Citation fragments distinguishable within the same paper

工作台 SHALL 按论文归并同一篇文章的引用，并保留每条引用的原编号和可用位置。API MAY 为引用提供长度有界的内部证据短摘录。旧结果缺少摘录时仍须可恢复。

#### Scenario: Two excerpts cite the same page

- **WHEN** 一个答案引用同一论文同页的两个不同证据片段
- **THEN** 论文标题只展示一次，两个片段分别使用答案中的引用编号
- **AND** 证据详情可用编号、位置和各自的短摘录区分，原文链接仍可按页打开

### Requirement: Follow-ups retain the conversation topic explicitly selected by the user

会话解析 MUST 优先保留用户明确讨论且可确认的主体。辅助引用不得改变主体。近期问题和有界早期线索仍无法确定对象时 MUST 澄清。

有同会话可用历史时，实时应用 SHALL 优先用一次有时限和输出限额的小模型或低推理强度模型判定是否需要改写或澄清。模型输入只含本轮问题和有界的用户问题线索。模型不可用、超时或输出无效时，使用保守的本地规则降级。独立问题保留原文。

#### Scenario: Follow-up concerns benchmark limitations rather than model limitations

- **WHEN** 用户询问 AgentBench 的评估范围并追问「它还存在哪些局限」
- **THEN** 本次查询以 AgentBench 本身的局限为目标，页面继续显示原问题
- **AND** 上一轮提及的受测模型和辅助引用不改变该查询主体

#### Scenario: Rewrite provider is unavailable or yields invalid output

- **WHEN** 一次有界解析调用失败、超时或返回非法结构
- **THEN** 应用不重试，只按本地规则安全解析，否则请求澄清
- **AND** 已取消的查询不会继续检索或写入已验证结果

### Requirement: 科研答案正文与检索详情分开呈现

实时问答正文 SHALL 展示直接回答用户问题的结论、必要限定和已验证引用。运行统计、工作流停止代码、证据需求标识和 Trace MUST 通过结构化字段与诊断界面展示。

#### Scenario: 保守结果仍有可验证结论

- **WHEN** 本轮返回部分结论或无法继续生成
- **THEN** 正文保留支持结论、原引用及简明证据边界，省略流程报告和用量正文
- **AND** 证据侧栏仍可查看证据覆盖、补查动作和停止原因

#### Scenario: 生成预算无法预留

- **WHEN** 剩余预算无法覆盖一次生成或重写
- **THEN** 本轮保留结构化停止原因，并在脱敏 Trace 中记录超过限额的预算维度

#### Scenario: 长证据下需要重写

- **WHEN** 首轮使用了较长证据且经校验需要重写
- **THEN** 系统按单次上限装配提示，并在独立的阶段累计上限内预留重写
- **AND** 调用次数、Token 和证据验证门禁继续生效

#### Scenario: 用户询问论文的检索方法

- **WHEN** 本轮问题要求解释文献中的检索和证据处理
- **THEN** 系统仍生成有依据的科研解释，引用沿用既有校验

### Requirement: 本地会话历史与轮次隔离

工作台 SHALL 提供独立会话的新建、列表、恢复和删除。原问题、状态及已验证结果 MUST 随会话持久化在本机的受控存储中。

#### Scenario: 刷新恢复历史

- **WHEN** 用户在已有会话产生问答后刷新页面或重启工作台
- **THEN** 用户可从侧栏恢复有序的原问题、回答与引用

#### Scenario: 取消或删除会话

- **WHEN** 用户取消请求、切换会话或删除有在途请求的会话
- **THEN** 系统不得将迟到结果写入其他会话或恢复已删除会话
- **AND** 运行中的任务收到取消信号，已取消轮次不用于后续检索

#### Scenario: 并发与存储达到上限

- **WHEN** 同会话已经有运行中的轮次或会话存储达到配置限额
- **THEN** 服务返回结构化失败，不新增模型调用

### Requirement: 有界的会话内追问

只有显式指定有效会话的实时查询 MAY 使用会话上下文。系统 MUST 从该会话最近的成功轮次有界提取主题线索，MAY 按长会话规则补充同会话早期的用户问题线索。回放、取消或错误轮次 MUST NOT 用于本轮会话解析，历史内容 MUST NOT 作为本轮事实证据。

#### Scenario: 可消解的近期论文指代

- **WHEN** 用户追问同会话最近讨论的唯一论文
- **THEN** 系统用补全主体后的问题进行本轮检索和证据验证，界面与历史保留用户原问题

#### Scenario: 新问题与有歧义的追问

- **WHEN** 用户明确提出独立问题，或可用的同会话线索仍无法确定追问主体
- **THEN** 独立问题保持原文，缺少明确主题的追问返回澄清提示
- **AND** 服务不从其他会话补全对象，也不把历史结论用作本轮事实证据

#### Scenario: 现有单轮请求和固定回放

- **WHEN** 客户端省略会话 ID 或运行既有固定回放
- **THEN** 查询沿用原行为且不读取或写入会话历史

### Requirement: Streaming workbench queries remain verified and cancellable

实时工作台 SHALL 通过独立 POST 流传输阶段状态与已验证正文。单次 JSON API MUST 保持兼容。

#### Scenario: Successful streamed conversation turn

- **WHEN** 用户发送实时问题
- **THEN** 工作台能在完成前接收阶段状态，校验后接收正文片段和一个最终响应
- **AND** 会话只保存一次规范回答和引用

#### Scenario: Streaming request is interrupted

- **WHEN** 用户停止查询、删除会话或连接断开
- **THEN** 终止在途任务并释放本轮运行槽
- **AND** 未完成内容不得写入成功历史

### Requirement: Long conversations retain bounded topic clues

应用 SHALL 在保存完整可展示历史时，仅从同会话挑选有界的早期用户问题线索。早期历史 MUST NOT 作为事实证据。

#### Scenario: A topic exits the recent context window

- **WHEN** 长会话追问仍依赖先前讨论的对象
- **THEN** 可将少量匹配或最近的早期线索一同交给本轮改写
- **AND** 一次上下文改写仍使用有界的输入，不额外请求历史摘要

### Requirement: Workbench library prioritizes and expands indexed documents

工作台 SHALL 在分页前把已入活动索引的论文放在前面。扩充 SHALL 使用有界的本地候选构建与既有校验、启用和回退路径。

#### Scenario: Documents span multiple pages

- **WHEN** 文献库同时存在已索引和未索引论文
- **THEN** 已索引论文在分页前排序，组内顺序稳定

#### Scenario: A curated local batch is activated

- **WHEN** 从现有本地论文构建批量候选
- **THEN** 原稿保持不可变，向量和关键词索引针对同一语料快照
- **AND** 只有运行时校验通过后才启用，旧快照仍可恢复

### Requirement: Answer drafts stream during model generation

流式查询 SHALL 在模型生成期间交付可展示正文草稿，MUST NOT 仅在完整结果返回后模拟流式。最终校验结果 SHALL 替换草稿，历史只保存最终结果。原始 JSON、思考和工具输入 MUST NOT 进入草稿正文。

#### Scenario: Provider emits text over several chunks

- **WHEN** 答案生成尚未结束但已经产生可解析正文
- **THEN** 客户端收到草稿事件并更新页面，随后由最终结果确认正文及引用

#### Scenario: Retry, cancellation or error

- **WHEN** 当前生成被重试、停止或失败
- **THEN** 清理旧草稿，关闭流，不将未核对内容写入历史

#### Scenario: Provider lacks streaming support

- **WHEN** Provider 明确不支持原生流
- **THEN** 使用有界的普通生成回退，最终结果和用量保持可诊断

### Requirement: 工作台按来源展示顺序统一引用编号

工作台 SHALL 按最终引用分组及组内展示顺序从 E1 连续编号。正文已知引用、引用按钮、证据侧栏及其无障碍名称 MUST 使用一致的展示编号。内部 citation_id 和来源标识 MUST 保持不变，历史回答 MUST 使用同一展示规则。

#### Scenario: 交错来源在分组后连续显示

- **WHEN** 引用依次来自论文 A 的 E2、论文 B 的 E1、论文 B 的 E4
- **THEN** 论文 A 显示 E1，论文 B 显示 E2、E3，正文相应引用同步显示新编号，原始证据、PDF 页码与摘录不变

#### Scenario: 未知引用与缺失来源安全展示

- **WHEN** 回答有未知方括号文本、空引用列表、无 PDF 链接或独立外部引用
- **THEN** 未知文本不获得错误引用链接，空列表正常渲染，无链接引用仍可打开对应证据卡片，外部来源标记和安全链接规则不变
