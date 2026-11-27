## ADDED Requirements

### Requirement: Structured tables retain headers and support bounded calculations

系统 SHALL 保留可靠 PDF 表格的表名、行列、单位和页码，在检索时提供带列标签的文本，并为用户提供显式表格浏览和有界数值排序、差值计算。异常表格或非数值单元格 MUST 返回可理解的失败。

#### Scenario: 正常操作

- **WHEN** 用户选择指标列排序或两行比较
- **THEN** 按数值计算并保留行名、列名和原文来源，规模受上限控制

#### Scenario: 数据缺失或达到限制

- **WHEN** 输入不完整、服务失败或达到配置上限
- **THEN** 返回有界、可诊断的降级结果，保持既有来源与数据可用
