## ADDED Requirements

### Requirement: 文献搜索后分页

系统 MUST 支持有界标题与编号搜索，先过滤全库再按 offset/limit 分页并返回匹配总数，MUST NOT 只搜索当前页面。入口位于文献页顶部与上传同行，清空恢复全库，旧请求不得覆盖新搜索。

#### Scenario: 搜索另一页的文献

- **WHEN** 目标不在当前页而标题匹配查询
- **THEN** 搜索结果包含目标，页码重置为首个结果页且 total 只计匹配项

#### Scenario: 无匹配或清空

- **WHEN** 搜索无结果或用户清空查询
- **THEN** 分别显示无匹配状态或恢复全库排序与分页
