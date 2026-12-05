# 有预算的可恢复抽取活动

## Why
旧图依赖少量代表片段及模型绑定缓存，正文关系未进入当前实时查询，需要在稳定来源和既有工作台基础上建设可验证的新图。

## What Changes
系统 MUST 在累计200万 Token 内按冻结窗口抽取、归一及复核，调用前预留且调用后核算所有重试。停止/重启 MUST 保留完成项及不确定用量账本。任务规模、并发、候选和重试 MUST 有配置上限；预算不足 MUST 暂停。

## Impact
适用 provenance-aware-knowledge-graph、query-application 与 PDF 生命周期。复用既有 Provider、稳定 Paper/Chunk/Evidence 和原文定位；新图使用独立版本及存储，不重命名旧来源。接续批准的四阶段图谱方案，不执行无界抽取、不自行归档。
