# 冻结并构建五十篇科研语料图

## Why
旧图依赖少量代表片段及模型绑定缓存，正文关系未进入当前实时查询，需要在稳定来源和既有工作台基础上建设可验证的新图。

## What Changes
系统 MUST 冻结约50篇20/15/10/5主题清单并记录来源与版本；先5篇试点再渐进扩展，质量或预算不满足 MUST 暂停。实际Token、事实来源、覆盖和磁盘 MUST 可审计；原稿和可用索引 MUST 保留。

## Impact
适用 provenance-aware-knowledge-graph、query-application 与 PDF 生命周期。复用既有 Provider、稳定 Paper/Chunk/Evidence 和原文定位；新图使用独立版本及存储，不重命名旧来源。接续批准的四阶段图谱方案，不执行无界抽取、不自行归档。
