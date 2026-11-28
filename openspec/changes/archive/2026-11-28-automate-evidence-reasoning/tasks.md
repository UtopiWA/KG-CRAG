# Tasks

## 历史实现与验证（08E 修订前）

- [x] 1. 自动表格计算和语义证据窗口接入实时问答
- [x] 2. 改善图谱参与与复杂排版原文定位
- [x] 3. 移除手动计算交互并同步文档
- [x] 4. 完成回归、真实模型与前端验证

## 验证记录

2026-11-27 执行 `pytest -W error`，398 passed、5 skipped。`ruff check .`、`ruff format --check .`、`mypy`（195 个源文件）及 `python scripts/export_model_schemas.py --check` 通过。`npm.cmd --prefix ui run build`（含 vue-tsc）、`npm.cmd --prefix ui test`（13 项）和 `openspec validate --all --strict`（16 项）通过。

正常实时工作流的真实模型与临时数字 PDF smoke 已生成正确差值及引用。随后在真实 GAIA 第 21 页验证研究服务的多层表头、选行和百分点运算，一次模型调用得出 63.6 个百分点，未单独重跑整个在线检索。浏览器确认原表浏览保留、手动计算控件移除、PDF 新标签页打开；附近页定位、无边框表格与补查重评另由自动测试覆盖。

按用户决定保留现有图谱批量上限。OCR 和正式准确率评测仍在范围外。临时测试服务已关闭，临时 PDF 和本次浏览器记录已清理。代码与文档保留供验收，未提交、未推送、未归档。

后续状态：实现已随3ab8184阶段提交；最新验证和在线验收边界见 docs/query_reliability.md。仍未推送、未归档。

## 08E 验收修订

- [x] 1. 删除程序计算和操作规划，原始表格值进入普通 Evidence，取消关键词触发。
- [x] 2. 更新版本化 Prompt、配置、来源回退和相关回归，清理失效数值工具及说明。

08F 改为程序提供真实窗口、深入档模型仅选已知来源 ID，不重试复制长摘录；前端只保留 PDF 阅读。当前规格/设计已同步，接续验证见 bound-adaptive-research 与 refine-workbench-controls。

## 08E 验证与交付边界

前端 18 项测试、类型检查和生产构建通过；Ruff、Schema 快照与 Python 全量检查记录见本轮交付。离线浏览器已验证 A/B 切换不串入草稿、侧栏一个转圈、文献库和新对话继续生成、第二请求 409、显式停止后取消，以及三条历史提问显示两个时间分隔。临时服务、数据库和脚本已清理。没有新增外部模型调用，新版模型算术与真实长会话质量仍由后续在线验收确认。保留本 change 供验收，不在本轮归档。

最终验证：`pytest -W error` 411 通过、5 跳过；`ruff check .`、`ruff format --check .`、`mypy`（201 源文件）、Schema 快照检查通过；前端 18 项测试与含类型检查的生产构建通过；OpenSpec 全量严格校验 16 项通过。

## User acceptance for archive (2026-11-28)

用户确认前述问题均已测试通过，授权同步主规格并归档。最新共同回归：Python 433 通过、5 跳过，前端 26 项与构建、Ruff、mypy、Schema 及 OpenSpec 检查通过。用户验收不外推为正式全语料准确率、真实长会话验收或新增在线服务测试。后续交付策略以 deliver-verified-answers 为准。
