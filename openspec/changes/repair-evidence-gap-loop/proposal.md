## 目标与范围

依赖plan-atomic-retrieval，适用evidence-sufficiency-corrective-workflow与query-application，落实COR-001、COR-008、OBS-002。见[多意图检索](../../../docs/query_reasoning.md)。风险是缺口诊断仍来自模型；保留源验证、错误停止及默认预算，不靠提高Token掩盖无增益。

保留局部支持与模型缺口，完整需求未满足不能误记充分；补查按缺失任务执行、保留子查询，记录新增支持及无增益；有限循环和预算不变。

不迁移原始文献或图，不做论文专名补丁；不覆盖已有前端修改，不自动归档或push。
