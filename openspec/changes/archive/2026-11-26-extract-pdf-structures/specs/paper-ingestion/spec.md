## ADDED Requirements

### Requirement: Digital PDF layout evidence preserves table and caption provenance

解析 SHALL 保留可靠识别的表格行列、图注和对应位置。表格行应在索引文本中保留列标签。记录 MUST 对应原 PDF 页和坐标，并有明确资源上限。

#### Scenario: A digital table is detected

- **WHEN** 数字 PDF 中含可提取文本和可靠行列的表格
- **THEN** 产物保留表头、各行、页内位置及可确认的表注
- **AND** 表格行进入检索文本，列标签可和数据核对

#### Scenario: Caption has a visible companion or no reliable match

- **WHEN** 页内可识别图注及邻近图片
- **THEN** 只有匹配唯一且距离与横向重叠满足门禁时才将图注关联到该图片
- **AND** 缺图、歧义或复杂版面时仍保留原有文本和可用坐标
