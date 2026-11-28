## ADDED Requirements

### Requirement: 冷目录读取减少重复文件操作

后端 SHALL 根据 offset/limit 返回指定页，冷目录汇总 MUST 避免对每篇 PDF 重复检查文件状态，并按配置版本复用路径解析。启动 SHOULD 预热目录，已有写入失效与外部变更时限 SHALL 保持。性能报告 MUST 区分缓存、冷读取及 HTTP 耗时，不保证任意负载下的固定延迟。

#### Scenario: 无目录缓存的首次查询

- **WHEN** 页面请求首个文献列表
- **THEN** 服务端在有界语料范围读取目录项并排序，返回指定页，不重复解析未变化配置或逐个多次检查 PDF
