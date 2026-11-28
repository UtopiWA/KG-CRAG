# Tasks

## 历史实现与验证（08E 修订前）

- [x] 1. 完成实现与正常入口连接
- [x] 2. 完成边界回归和相关检查
- [x] 3. 同步文档与验证记录

## 验证记录

2026-11-27，本组变更的全量 pytest -W error 通过 379 项、跳过 5 项，mypy 通过 193 个源文件。ruff check、ruff format --check、Schema 快照检查与 OpenSpec 全量严格校验通过。前端 13 项测试与生产构建通过。

真实抽取、缓存复用和图查询的结果及局限见 docs/evidence_quality.md。浏览器验证了真实 PDF 引用高亮及缩放后重绘，表格接口由原生网格 PDF 回归覆盖。保持 change 以供用户验收，归档等待批准。

## 08E 验收修订

- [x] 1. 移除计算接口，保留原始表格浏览和来源字段，同步测试及说明。

08F 进一步移除前端原表浏览器，后台原表 API 保留，窗口与缓存按请求档位约束；当前规格/设计已同步，接续验证见 bound-adaptive-research 与 refine-workbench-controls。

## 08E 验证与交付边界

前端 18 项测试、类型检查和生产构建通过；Ruff、Schema 快照与 Python 全量检查记录见本轮交付。离线浏览器已验证 A/B 切换不串入草稿、侧栏一个转圈、文献库和新对话继续生成、第二请求 409、显式停止后取消，以及三条历史提问显示两个时间分隔。临时服务、数据库和脚本已清理。没有新增外部模型调用，新版模型算术与真实长会话质量仍由后续在线验收确认。保留本 change 供验收，不在本轮归档。

最终验证：`pytest -W error` 411 通过、5 跳过；`ruff check .`、`ruff format --check .`、`mypy`（201 源文件）、Schema 快照检查通过；前端 18 项测试与含类型检查的生产构建通过；OpenSpec 全量严格校验 16 项通过。

## User acceptance for archive (2026-11-28)

用户确认前述问题均已测试通过，授权同步主规格并归档。最新共同回归：Python 433 通过、5 跳过，前端 26 项与构建、Ruff、mypy、Schema 及 OpenSpec 检查通过。用户验收不外推为正式全语料准确率、真实长会话验收或新增在线服务测试。后续交付策略以 deliver-verified-answers 为准。
