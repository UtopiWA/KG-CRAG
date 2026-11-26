## Why

用户需在检索期间及时看到阶段进度，并能在长会话中追问较早谈过的对象。

## What Changes

- 工作台使用可取消的 POST 事件流，校验后分段交付正文，最终事件提交规范结果。
- 保留单次 JSON 查询接口。近期用户问题之外，选取同会话的少量旧轮次线索。保留完整展示历史并提高保留上限。

## Capabilities

### Modified Capabilities

- `query-application`：实时进度、已验证正文与有界长会话线索。
