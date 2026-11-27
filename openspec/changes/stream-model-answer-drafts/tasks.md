# Tasks

- [x] 1. 可选原生流协议、逐请求 usage 和关闭语义
- [x] 2. 增量正文解析、草稿事件与前端替换
- [x] 3. 取消、异常、重写、并发与兼容回归
- [x] 4. 真实 Provider 及浏览器可见增量验证，更新文档

真实 HippoRAG Provider 产生14次原生草稿，最终 accepted。浏览器使用完全离线临时服务确认 First → First streamed → Verified final answer，可见增长后最终替换。二者为分层验证，不冒充真实模型浏览器端到端测试。临时服务及脚本已清理，不归档。

最终检查：pytest -W error 为412通过、5跳过；ruff check、format --check、mypy（201源文件）、Schema快照检查通过；前端构建、13项测试与OpenSpec19项严格校验通过。未推送，未归档。
