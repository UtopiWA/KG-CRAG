# Tasks

- [x] 1. 实现有界、版本化、按渠道的查询规划与预算回退
- [x] 2. 连接首次 Hybrid、缺口补查与 Web，保持原问题重排和旧数据兼容
- [x] 3. 覆盖参数传递、缺口反馈、重复查询、异常和预算回归
- [x] 4. 同步运行文档、Schema 和学习资料并运行检查

## 验证记录

2026-11-26，pytest -W error 通过 362 项、跳过 5 项。ruff check、ruff format --check、mypy、Schema 快照检查、OpenSpec 全量严格校验及 git diff --check 通过。

运行手册、架构索引和 Schema 快照已同步。当前语义保持依赖版本化提示词，线上模型与 Tavily 的真实质量和延迟仍待实际问题验证。
