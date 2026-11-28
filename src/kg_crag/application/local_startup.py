"""只为默认本地实时环境准备 Qdrant，不管理用户自定义服务。"""

import http.client
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from kg_crag.settings import Settings


def _managed_local(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as error:
        raise RuntimeError("Qdrant 地址配置无效，请检查本地配置。") from error
    return (
        parsed.scheme == "http"
        and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        and port == 6333
        and parsed.path in {"", "/"}
        and not (parsed.query or parsed.fragment or parsed.username or parsed.password)
    )


def _ready(settings: Settings) -> bool:
    parsed = urlsplit(settings.qdrant_url)
    connection = http.client.HTTPConnection(parsed.hostname or "localhost", 6333, timeout=1)
    try:
        headers = {"api-key": settings.qdrant_api_key} if settings.qdrant_api_key else {}
        connection.request("GET", "/readyz", headers=headers)
        response = connection.getresponse()
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def _docker(command: list[str], root: Path, timeout: int, message: str) -> None:
    try:
        result = subprocess.run(  # noqa: S603 - 参数为固定 Docker 子命令，不经 shell
            command, cwd=root, capture_output=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(message) from error
    if result.returncode:
        # Compose 输出可能包含配置内容，启动错误不直接转发到终端。
        raise RuntimeError(message)


def prepare_local_qdrant(
    settings: Settings, root: Path, *, auto_start: bool = True, wait_seconds: int = 60
) -> None:
    if not 1 <= wait_seconds <= 180:
        raise ValueError("Qdrant 等待时间必须在 1 到 180 秒内。")
    if not settings.enable_live_query or not auto_start or not _managed_local(settings.qdrant_url):
        return
    if _ready(settings):
        print("复用已就绪的本地 Qdrant。", flush=True)
        return
    docker = shutil.which("docker")
    if docker is None:
        raise RuntimeError("找不到 Docker。请安装并打开 Docker Desktop，或配置已有 Qdrant 服务。")
    _docker(
        [docker, "info", "--format", "{{.ServerVersion}}"],
        root,
        10,
        "Docker 服务未就绪，请先打开 Docker Desktop 后重试。",
    )
    print("正在准备本地 Qdrant 容器，首次可能需要下载镜像…", flush=True)
    _docker(
        [docker, "compose", "--profile", "stores", "up", "-d", "--no-deps", "qdrant"],
        root,
        120,
        "Qdrant 容器未能启动，请检查 Docker Compose 和 6333 端口。",
    )
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if _ready(settings):
            print("本地 Qdrant 已就绪。", flush=True)
            return
        time.sleep(0.5)
    raise RuntimeError("等待 Qdrant 就绪超时。请检查容器状态，或使用 --qdrant-wait 延长等待。")
