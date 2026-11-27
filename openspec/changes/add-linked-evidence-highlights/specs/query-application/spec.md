## ADDED Requirements

### Requirement: Citation links highlight matching source text in the PDF reader

完整定位文本 SHALL 允许覆盖最多 8,000 字符的来源窗口，与卡片短预览分离。完整连续匹配 MUST 防止共用前缀误标。内部引用 SHALL 能携带有界原文摘录，在 PDF 阅读页匹配并高亮原文，切换页和缩放时 SHALL 更新高亮。不能匹配时 MUST 保留阅读能力并提示。外部引用及旧引用 MUST 继续可用。

#### Scenario: 正常操作

- **WHEN** 用户打开回答引用
- **THEN** 在原页展示匹配片段并反馈是否找到，历史链接缺少摘录仍可阅读

#### Scenario: 数据缺失或达到限制

- **WHEN** 输入不完整、服务失败或达到配置上限
- **THEN** 返回有界、可诊断的降级结果，保持既有来源与数据可用
