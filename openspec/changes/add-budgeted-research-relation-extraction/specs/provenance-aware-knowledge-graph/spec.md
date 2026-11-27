## ADDED Requirements

### Requirement: Budgeted research extraction supplies full contracts and usage

抽取 SHALL 提供完整关系契约、论文上下文及版本化提示词，保留有效候选及原文溯源。真实调用 MUST 有输出和时间限制，实际用量或显式估算 MUST 记入预算。已缓存正文图 SHALL 能按来源版本加载至实时查询。

#### Scenario: 正常操作

- **WHEN** 一个候选非法或引用不在原文
- **THEN** 拒绝该候选并保留可验证事实，版本不符的缓存不会进入图

#### Scenario: 数据缺失或达到限制

- **WHEN** 输入不完整、服务失败或达到配置上限
- **THEN** 返回有界、可诊断的降级结果，保持既有来源与数据可用
