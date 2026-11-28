- [x] 1. 记录实际 GAIA 阶段用量、Provider 行为与预算根因。
- [x] 2. 请求级研究档位、轻量来源准备、紧凑语义评估与故障停止。
- [x] 3. JSON/non-thinking 适配、真实用量与预算硬限制修复。
- [x] 4. 有界 PDF 缓存及相关正常、失败、上限回归。
- [x] 5. 完整检查、Schema、架构与学习文档同步。

2026-11-28：`pytest -W error` 422 通过、5 跳过；Ruff 检查及格式检查、mypy（202 源文件）、Schema 快照通过。前端 22 项测试及含类型检查的构建通过，OpenSpec 全量严格校验 18 项通过。既有 GAIA 只读 Trace、本地 PDF 冷热缓存测量和离线工作流回归见 `docs/research_budget.md`。没有新外部模型调用，不声称真实 GAIA 质量和用量已复测。保留 change 等待用户验收，不归档。

## User acceptance for archive (2026-11-28)

用户确认前述问题均已测试通过，授权同步主规格并归档。最新共同回归：Python 433 通过、5 跳过，前端 26 项与构建、Ruff、mypy、Schema 及 OpenSpec 检查通过。用户验收不外推为正式全语料准确率、真实长会话验收或新增在线服务测试。后续交付策略以 deliver-verified-answers 为准。
