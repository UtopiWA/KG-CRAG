## ADDED Requirements

### Requirement: Structured tables retain original values and source locations

系统 SHALL 保留可靠 PDF 表格的表名、行列、单位和页码，在检索时提供带列标签的文本。普通问答 SHALL 提供原始数值给回答模型推导，不再规划或执行程序计算，不依赖问题关键词。界面通过 PDF 阅读原文，不单设表格浏览入口。异常表格 MUST 有界降级，缺失值和误差范围 MUST 原样保留。

#### Scenario: 正常操作

- **WHEN** 用户在普通问答中询问指标排名或数值差异
- **THEN** 系统提供原表值，保留行名、列名和原文来源，规模受上限控制

#### Scenario: 数据缺失或达到限制

- **WHEN** 输入不完整、服务失败或达到配置上限
- **THEN** 返回有界、可诊断的降级结果，保持既有来源与数据可用
