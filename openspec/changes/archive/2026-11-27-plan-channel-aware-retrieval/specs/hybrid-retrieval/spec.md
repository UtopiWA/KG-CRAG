## ADDED Requirements

### Requirement: Channel-aware queries preserve the requested information

实时应用 SHALL 有界生成 Dense、Sparse 与 Web 对应查询，保留完整问题用于回答和重排。规划 MUST 保持多对象、比较、否定及关系约束，MUST NOT 自动推断论文过滤条件或把猜测答案加入查询。

#### Scenario: Hybrid query uses two representations

- **WHEN** 用户提交有效实时问题
- **THEN** Dense 使用语义查询，Sparse 使用关键词查询，重排使用完整问题
- **AND** 现有未指定渠道查询的调用保持兼容

#### Scenario: Planning fails or exceeds the available budget

- **WHEN** 规划超时、输出无效或预算不足
- **THEN** 系统使用有界回退并记录规划来源，失败调用计入预算
- **AND** 不隐藏重试，取消向上传播
