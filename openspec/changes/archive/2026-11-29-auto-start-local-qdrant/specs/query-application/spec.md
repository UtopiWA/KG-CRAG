## ADDED Requirements

### Requirement: 实时启动有界准备默认本地 Qdrant

实时启动器 SHALL 默认复用已就绪的本地 Qdrant，默认本地 HTTP 6333 配置不可用时 SHALL 只启动 Compose qdrant 并有界等待。离线模式、显式跳过或自定义服务 MUST 不自动管理容器。失败 MUST 提供安全提示，不泄露密钥或原始 Docker 输出，不删除或停止卷和服务。

#### Scenario: 本地服务已就绪

- **WHEN** 运行实时启动命令且 readyz 成功
- **THEN** 直接复用服务，不要求 Docker CLI 或创建重复容器

#### Scenario: 本地容器停止

- **WHEN** 默认本地服务未就绪且 Docker 可用
- **THEN** 启动唯一 qdrant 服务，在时限内确认就绪后启动应用

#### Scenario: 自定义服务或 Docker 失败

- **WHEN** 使用自定义配置、显式跳过，或 Docker 不可用、启动失败及就绪超时
- **THEN** 前者不启动容器，后者清楚停止启动并给出有界诊断，不修改用户配置和数据
