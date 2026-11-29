# 图与原文联合检索及浏览

## Why
旧图依赖少量代表片段及模型绑定缓存，正文关系未进入当前实时查询，需要在稳定来源和既有工作台基础上建设可验证的新图。

## What Changes
系统 MUST 从实体及原文共同定位图候选，有界传播后返回统一 Evidence，限定条件和支持摘录 MUST 可读且有效；运行图 MUST 仅包含活动文本语料。界面 MUST 提供覆盖、局部关系和来源跳转，不泄露内部路径。

## Impact
适用 provenance-aware-knowledge-graph、query-application 与 PDF 生命周期。复用既有 Provider、稳定 Paper/Chunk/Evidence 和原文定位；新图使用独立版本及存储，不重命名旧来源。接续批准的四阶段图谱方案，不执行无界抽取、不自行归档。
