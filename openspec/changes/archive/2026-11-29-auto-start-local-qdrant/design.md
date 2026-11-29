# Design

可复用启动逻辑位于 application/local_startup.py，脚本只编排。自动管理限定 http、loopback、6333、无额外路径/查询的配置；自定义配置交给既有运行时 readiness。复用的服务不需要 Docker。未就绪时检查 Docker CLI/daemon，通过 compose --profile stores up -d --no-deps qdrant 启动唯一服务，轮询 readyz。HTTP 连接不跟随跳转；密钥仅进请求头，不输出 URL 凭据、Docker 捕获输出或密钥。

CLI 提供 --no-start-qdrant 退出自动准备，--qdrant-wait 设置 1–180 秒就绪等待，默认 60。Docker info 与 Compose 命令自身也有超时，异常转为安全中文错误；不自动启动 Docker Desktop，提示先打开。Ctrl+C 停应用，Qdrant 和卷继续保留。

只用离线替身测试复用、启动、配置隔离、失败、超时及命令范围；容器配置校验可实际执行，不重启用户已有数据库。新 change 完成后等待用户验收，不自动归档。
