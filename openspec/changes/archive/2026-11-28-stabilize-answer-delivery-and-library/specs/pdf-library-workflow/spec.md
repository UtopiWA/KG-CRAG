## ADDED Requirements

### Requirement: 文献分页复用有界目录且明确整体回退

列表和详情 SHALL 共享有时限的目录缓存，并合并并发读取；上传、任务和启用变化 MUST 使缓存失效，外部变化 MUST 在配置时限内可见。维护 API 的回退 MUST 明确恢复整套索引而非单篇删除；接续 delete-library-documents 从普通页面移除整体回退。

#### Scenario: 连续翻页

- **WHEN** 用户在缓存有效期内读取不同页
- **THEN** 复用相同排序目录，不重新解析全部元数据和基线索引

#### Scenario: 上传或快照变化

- **WHEN** 新文献发布、任务推进或索引启用
- **THEN** 下一次读取反映最新状态，回退保留原文并整体切回上一索引
