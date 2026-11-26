## Why

工作台已有真实科研问题、会话历史和可核对的原文引用。导航中的固定案例会占用会话入口空间，也容易与实际问答混淆。

## What Changes

- 移除固定案例导航和前端回放请求、标签与渲染分支。
- 问答界面统一提交实时查询。首页提示可填入真实论文问题，文献库和对话历史仍可打开。
- 离线回放留在 API 与自动验收中，以维持已发布契约。

## Capabilities

### Modified Capabilities

- `query-application`：工作台只展示实时问答。

## Impact

影响 Vue 工作台、启动说明和展示验收。后端回放 API、Compose profile、已保存会话及数据库保持原契约。
