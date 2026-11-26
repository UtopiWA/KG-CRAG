## Why

已有本地 PDF 明显多于活动索引。工作台需要优先展示可问答的文章，并支持从本地已登记论文扩充索引。

## What Changes

- API 在分页前按已入活动索引优先排序。
- 支持有界批量构建与显式启用，复用既有 Dense、Sparse、候选校验和回退契约。用本地已有论文扩充演示索引。

## Capabilities

### Modified Capabilities

- `query-application`：已入索引优先及本地批量扩充。
