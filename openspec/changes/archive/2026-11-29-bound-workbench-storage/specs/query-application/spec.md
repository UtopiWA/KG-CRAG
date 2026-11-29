## ADDED Requirements

### Requirement: 可解释的物理与开发缓存边界

新 Qdrant 集合 MUST 使用配置给出的有限目标分段，MUST 保持既有向量身份兼容。开发缓存 MUST 有统一位置和清理说明，Docker 依赖安装层 MUST 不因单纯源码变化重新安装依赖。普通启动 MUST NOT 清理全局 Docker 缓存；全局 GC 持久修改 MUST 取得用户明确选择且保留其他配置。

#### Scenario: 源码更新

- **WHEN** 只修改源码再构建镜像
- **THEN** 可复用依赖安装层，不产生新的完整依赖层
