## ADDED Requirements

### Requirement: 回答结构失败不得反复覆盖可见草稿

系统 SHALL 向模型提供与解析器一致的生成 Schema，保留真实引用校验。重试 MUST 有界且不得重复清空重播草稿。失败 MUST 区分生成格式问题和文献不足，错误诊断 MUST 不保存模型正文。

#### Scenario: 已有充分证据但生成缺少非事实元数据

- **WHEN** 回答缺少 claim_type 或 confidence
- **THEN** 使用 fact 和保守的零自评分，仍校验全部事实引用与需求绑定

#### Scenario: 两次生成结构错误

- **WHEN** 生成仍不符合 Schema
- **THEN** 后台最多重试既有允许次数，不反复重播，最终明确显示生成格式失败，并记录有界字段路径
