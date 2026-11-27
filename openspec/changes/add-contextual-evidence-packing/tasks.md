# Tasks

- [x] 1. 完成实现与正常入口连接
- [x] 2. 完成边界回归和相关检查
- [x] 3. 同步文档与验证记录

## 验证记录

2026-11-27，本组变更的全量 pytest -W error 通过 379 项、跳过 5 项，mypy 通过 193 个源文件。ruff check、ruff format --check、Schema 快照检查与 OpenSpec 全量严格校验通过。前端 13 项测试与生产构建通过。

真实抽取、缓存复用和图查询的结果及局限见 docs/evidence_quality.md。浏览器验证了真实 PDF 引用高亮及缩放后重绘，表格接口由原生网格 PDF 回归覆盖。保持 change 以供用户验收，归档等待批准。
