## 目标与范围

依赖plan-atomic-retrieval及repair-evidence-gap-loop，适用provenance-aware-knowledge-graph、query-aligned-graph与query-application。见[多意图检索](../../../docs/query_reasoning.md)。主要风险是缺边、归一遗漏及关系限定不足；不自动补抽、不迁移SQLite、不把图交集为空解释为对象不存在。

图检索保留完整问题，使用已知关系类型及别名归一化执行分组/并集/共同交集，双方路径均返回原文；PPR继续服务开放式查询，无交集不宣称不存在。

不迁移原始文献或图，不做论文专名补丁；不覆盖已有前端修改，不自动归档或push。
