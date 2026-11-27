# 图查询接入

目标是完善科研文献问答中的图查询接入，沿用稳定 Paper、Chunk、Evidence ID 与有界资源约束。

范围覆盖 provenance-aware-knowledge-graph，保持现有 API 和历史数据兼容。正式评测、新测试集及无界在线调用属于范围外。主要风险为来源错配和资源消耗，采用来源校验、显式限制、失败降级和定向回归控制。
