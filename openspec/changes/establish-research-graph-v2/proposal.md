# 科研关系图谱 V2 持久化

## Why
旧图依赖少量代表片段及模型绑定缓存，正文关系未进入当前实时查询，需要在稳定来源和既有工作台基础上建设可验证的新图。

## What Changes
系统 MUST 持久化稳定实体、窗口及论断，保留原文摘录、Chunk/页码/版本、对象与实验条件；事实发布 MUST 原子且独立于当前问答模型。删除或变更来源 MUST 使不兼容事实退出运行图，不破坏旧来源审计。

## Impact
适用 provenance-aware-knowledge-graph、query-application 与 PDF 生命周期。复用既有 Provider、稳定 Paper/Chunk/Evidence 和原文定位；新图使用独立版本及存储，不重命名旧来源。接续批准的四阶段图谱方案，不执行无界抽取、不自行归档。
