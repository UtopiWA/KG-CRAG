## ADDED Requirements

### Requirement: Corrective query planning responds to evidence gaps

补查 SHALL 依据缺失需求、已有证据的有界摘要及此前查询调整检索文本。完全重复的内部检索请求 MUST 避免再次执行。Web 规划 MUST 沿用内部证据不足、用户许可、可信来源和预算约束。

#### Scenario: Evidence covers only part of the question

- **WHEN** 当前证据遗漏比较一侧、结果或实验设置
- **THEN** 下一次查询针对对应缺口，同时保留完整问题的对象和限定
- **AND** 覆盖判断仍由实际检索证据确定

#### Scenario: Planner repeats a previous query

- **WHEN** 规划生成此前已使用的查询文本
- **THEN** 使用缺口回退查询，内部检索的全部目标渠道仍重复时跳过对应动作
