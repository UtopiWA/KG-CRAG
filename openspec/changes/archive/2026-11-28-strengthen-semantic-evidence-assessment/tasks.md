# Tasks

- [x] 1. 复现 HippoRAG 并记录证据与阶段预算
- [x] 2. 子窗口及按需表格处理，接入模型语义覆盖
- [x] 3. 修复预算及用量诊断，同步运行说明
- [x] 4. 完成异常、上限、补查及真实问答验证

真实 HippoRAG 已返回 accepted、约8,288 Token 和引用。新版 GAIA 在线复测被自动审批拒绝，不计为通过。原历史缺失完整 Trace，不臆测当时触发维度。见 docs/query_reliability.md，不归档。

最终检查：pytest -W error 为412通过、5跳过；ruff check、format --check、mypy（201源文件）、Schema快照检查通过；前端构建、13项测试与OpenSpec19项严格校验通过。未推送，未归档。
