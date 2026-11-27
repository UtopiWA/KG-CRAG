# 08E 验收修订后的设计

删除程序数值工具、运算规划 Schema、计算 Evidence 和计算接口，原始表格在召回来源页有界恢复，无关键词门禁，原表不进入整理模型 Prompt。原表作为带列标签、单位、页码和 source_id 的普通 Evidence，Provider 失败仍保留。回答模型根据原值推导并说明来源及单位，不能把推导冒充原文。

保留普通原文窗口选择、邻接补充、图缓存刷新与原表浏览。旧表格 API 的 sort/difference operation 返回 422，删除 calculation 响应字段，这是用户授权的精简。版本化 research-evidence-v2 与 grounded-answer-v5 替代旧提示词，旧历史不迁移。图谱限额和 OCR 边界不变。

历史设计及验证仅说明早期程序计算方案，不代表新版模型推导在线验收。默认验证原表、来源、失败、上限与普通问答通路，无网络调用。
